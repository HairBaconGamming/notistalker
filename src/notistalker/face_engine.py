from __future__ import annotations

import hashlib
import io
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .face_repository import normalize_embedding

MAX_FACE_IMAGE_BYTES = 4 * 1024 * 1024
MAX_FACE_IMAGE_PIXELS = 16_000_000
MAX_MODEL_BYTES = 64 * 1024 * 1024


class FaceEngineUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class FaceModelSpec:
    filename: str
    url: str
    sha256: str
    license_name: str
    max_bytes: int = MAX_MODEL_BYTES


@dataclass(frozen=True)
class DetectedFace:
    embedding: list[float]
    bbox: list[int]
    crop_png: bytes
    score: float


DEFAULT_FACE_MODEL_SPECS = [
    FaceModelSpec(
        filename="face_detection_yunet_2023mar.onnx",
        url="https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        sha256="8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        license_name="OpenCV Zoo model license",
    ),
    FaceModelSpec(
        filename="face_recognition_sface_2021dec.onnx",
        url="https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        sha256="0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
        license_name="OpenCV Zoo model license",
    ),
]


class OnnxFaceEngine:
    def __init__(self, detector_path: Path, recognizer_path: Path):
        self.detector_path = Path(detector_path)
        self.recognizer_path = Path(recognizer_path)
        self._detector: Any = None
        self._session: Any = None
        self._input_name = ""
        self._lock = threading.Lock()

    def _load(self) -> None:
        if self._detector is not None and self._session is not None:
            return
        try:
            import cv2
            import onnxruntime as ort
        except ImportError as error:
            raise FaceEngineUnavailable("Cần cài optional extra 'faces' để chạy nhận diện local.") from error
        if not self.detector_path.is_file() or not self.recognizer_path.is_file():
            raise FaceEngineUnavailable("Model khuôn mặt chưa được tải đầy đủ.")
        try:
            self._detector = cv2.FaceDetectorYN_create(str(self.detector_path), "", (320, 320), 0.65, 0.3, 5000)
            session_options = ort.SessionOptions()
            session_options.log_severity_level = 3
            self._session = ort.InferenceSession(str(self.recognizer_path), sess_options=session_options, providers=["CPUExecutionProvider"])
            self._input_name = self._session.get_inputs()[0].name
        except Exception as error:
            raise FaceEngineUnavailable(f"Không thể nạp model khuôn mặt: {error}") from error

    def analyze(self, image_bytes: bytes) -> list[DetectedFace]:
        if not image_bytes or len(image_bytes) > MAX_FACE_IMAGE_BYTES:
            raise ValueError("Ảnh phải có nội dung và không vượt quá 4MB.")
        self._load()
        import cv2
        import numpy as np
        from PIL import Image

        try:
            with Image.open(io.BytesIO(image_bytes)) as source:
                source.verify()
            with Image.open(io.BytesIO(image_bytes)) as source:
                image = source.convert("RGB")
                if image.width * image.height > MAX_FACE_IMAGE_PIXELS:
                    raise ValueError("Ảnh vượt giới hạn pixel cho phép.")
                image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                rgb = np.asarray(image)
        except Exception as error:
            raise ValueError(f"Không thể decode ảnh khuôn mặt: {error}") from error

        with self._lock:
            detector = self._detector
            height, width = rgb.shape[:2]
            detector.setInputSize((width, height))
            _, detected = detector.detect(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        if detected is None:
            return []
        results: list[DetectedFace] = []
        for row in detected[:5]:
            x, y, w, h = [int(value) for value in row[:4]]
            pad_x, pad_y = int(w * 0.18), int(h * 0.18)
            left, top = max(0, x - pad_x), max(0, y - pad_y)
            right, bottom = min(width, x + w + pad_x), min(height, y + h + pad_y)
            if right - left < 24 or bottom - top < 24:
                continue
            crop = rgb[top:bottom, left:right]
            resized = cv2.resize(crop, (112, 112), interpolation=cv2.INTER_AREA)
            tensor = (resized.astype("float32") - 127.5) / 127.5
            tensor = np.transpose(tensor, (2, 0, 1))[None, :, :, :]
            with self._lock:
                output = self._session.run(None, {self._input_name: tensor})[0][0]
            embedding = normalize_embedding(output.tolist())
            if not embedding:
                continue
            png = Image.fromarray(crop)
            buffer = io.BytesIO()
            png.save(buffer, format="PNG", optimize=True)
            results.append(DetectedFace(embedding=embedding, bbox=[left, top, right, bottom], crop_png=buffer.getvalue(), score=float(row[-1])))
        return results


class FaceModelManager:
    def __init__(self, model_dir: Path, specs: list[FaceModelSpec], client_factory=httpx.Client):
        self.model_dir = Path(model_dir)
        self.specs = list(specs)
        self.client_factory = client_factory
        self.state = "empty"
        self.progress = 0
        self.error = ""
        self._lock = threading.Lock()
        self.refresh()

    def _valid_existing_file(self, spec: FaceModelSpec) -> bool:
        target = self.model_dir / spec.filename
        if not target.is_file() or target.stat().st_size > spec.max_bytes:
            return False
        digest = hashlib.sha256()
        with target.open("rb") as source:
            for chunk in iter(lambda: source.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest() == spec.sha256

    def refresh(self) -> None:
        if all(self._valid_existing_file(spec) for spec in self.specs):
            self.state = "ready"
            self.progress = 100
            self.error = ""
        elif self.state != "loading":
            self.state = "empty"
            self.progress = 0

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "progress": self.progress, "error": self.error, "model_version": "yunet-sface-v1"}

    @staticmethod
    def _validate_url(url: str) -> None:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").casefold()
        allowed = ("github.com", "raw.githubusercontent.com", "media.githubusercontent.com", "objects.githubusercontent.com")
        if parsed.scheme != "https" or not any(host == item or host.endswith("." + item) for item in allowed):
            raise FaceEngineUnavailable("Nguồn tải model không hợp lệ.")

    def _download(self, spec: FaceModelSpec) -> None:
        target = self.model_dir / spec.filename
        if target.is_file():
            if self._valid_existing_file(spec):
                return
            quarantine = target.with_name(f"{target.name}.invalid-{int(time.time())}")
            target.replace(quarantine)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        digest = hashlib.sha256()
        total = 0
        url = spec.url
        for redirect in range(4):
            self._validate_url(url)
            with self.client_factory(timeout=30.0, follow_redirects=False) as client:
                with client.stream("GET", url) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise FaceEngineUnavailable("Redirect model thiếu Location.")
                        url = str(response.url.join(location))
                        continue
                    if response.status_code != 200:
                        raise FaceEngineUnavailable(f"Tải model thất bại: HTTP {response.status_code}")
                    try:
                        with temporary.open("wb") as output:
                            for chunk in response.iter_bytes(65536):
                                total += len(chunk)
                                if total > spec.max_bytes:
                                    raise FaceEngineUnavailable("Model vượt giới hạn dung lượng.")
                                digest.update(chunk)
                                output.write(chunk)
                    except Exception:
                        temporary.unlink(missing_ok=True)
                        raise
            break
        else:
            raise FaceEngineUnavailable("Quá nhiều redirect khi tải model.")
        if total == 0 or digest.hexdigest() != spec.sha256:
            temporary.unlink(missing_ok=True)
            raise FaceEngineUnavailable("Checksum model không khớp; file đã bị xóa.")
        temporary.replace(target)

    def ensure_models(self) -> None:
        with self._lock:
            if self.state == "ready":
                return
            self.state = "loading"
            self.progress = 5
            self.error = ""
            try:
                for index, spec in enumerate(self.specs):
                    self._download(spec)
                    self.progress = 5 + int((index + 1) / len(self.specs) * 90)
                self.state = "ready"
                self.progress = 100
            except Exception as error:
                self.state = "error"
                self.error = str(error)
                raise

    def engine(self) -> OnnxFaceEngine:
        if len(self.specs) != 2:
            raise FaceEngineUnavailable("Model manifest chưa đủ detector/recognizer.")
        self.ensure_models()
        return OnnxFaceEngine(self.model_dir / self.specs[0].filename, self.model_dir / self.specs[1].filename)
