import os
import sys
from pathlib import Path

# Bản đóng gói (PyInstaller) không có CA bundle mặc định của OpenSSL, nên các thư viện
# HTTPS (httpx, urllib) sẽ báo FileNotFoundError trong ssl.create_default_context.
# Trỏ SSL_CERT_FILE về cacert.pem đi kèm certifi trước khi tạo bất kỳ kết nối nào.
try:
    import certifi

    _ca_bundle = certifi.where()
    if os.path.isfile(_ca_bundle):
        os.environ.setdefault("SSL_CERT_FILE", _ca_bundle)
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from notistalker.app import main

if __name__ == "__main__":
    main()
