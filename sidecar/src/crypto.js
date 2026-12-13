import { createCipheriv, createDecipheriv } from "node:crypto";

export function encryptGcm(key, nonce, plaintext, aad) {
  const cipher = createCipheriv("aes-256-gcm", key, nonce);
  cipher.setAAD(aad);
  const body = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  const tag = cipher.getAuthTag();
  if (body.length !== plaintext.length || tag.length !== 16) throw new Error("encryption_failed");
  return Buffer.concat([body, tag]);
}

export function decryptGcm(key, nonce, ciphertext, aad) {
  if (ciphertext.length < 16) throw new Error("ciphertext_too_short");
  const body = ciphertext.subarray(0, ciphertext.length - 16);
  const tag = ciphertext.subarray(ciphertext.length - 16);
  const decipher = createDecipheriv("aes-256-gcm", key, nonce);
  decipher.setAAD(aad);
  decipher.setAuthTag(tag);
  return Buffer.concat([decipher.update(body), decipher.final()]);
}
