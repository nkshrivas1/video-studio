"""
Optional Amazon S3 storage adapter for Video Studio.

Activated automatically when S3_BUCKET is set in .env (falls back cleanly to local disk
when empty so local dev needs zero AWS setup).

On EC2, attach an IAM Instance Role with s3:PutObject, s3:GetObject, s3:DeleteObject
scoped to this single bucket — zero AWS access keys needed in .env.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


class S3Store:
    def __init__(self) -> None:
        self.bucket = os.environ.get("S3_BUCKET", "").strip()
        self.region = os.environ.get("S3_REGION", "").strip() or os.environ.get("AWS_DEFAULT_REGION", "ap-south-1")
        self.prefix = os.environ.get("S3_PREFIX", "").strip().strip("/")
        self.presign_ttl = max(300, int(os.environ.get("S3_PRESIGN_TTL_SEC", "3600")))
        self.enabled = False
        self.last_error = ""
        self._client = None

        if self.bucket:
            self._init_client()

    def _init_client(self) -> None:
        try:
            import boto3
            from botocore.config import Config
            kwargs: dict[str, Any] = {
                "region_name": self.region,
                "config": Config(signature_version="s3v4"),
            }
            ak = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
            sk = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
            st = os.environ.get("AWS_SESSION_TOKEN", "").strip()
            if ak and sk:
                kwargs["aws_access_key_id"] = ak
                kwargs["aws_secret_access_key"] = sk
                if st:
                    kwargs["aws_session_token"] = st
                auth_mode = "access_key"
            else:
                # Clear empty strings so boto3 cleanly falls through to EC2 IAM Instance Role
                for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
                    if not os.environ.get(k, "").strip():
                        os.environ.pop(k, None)
                auth_mode = "iam_role"

            self._client = boto3.client("s3", **kwargs)
            self._auth_mode = auth_mode
            self.enabled = True
            self.last_error = ""
            print(f"[s3_store] Enabled S3 bucket '{self.bucket}' (region={self.region}, auth={auth_mode}).", flush=True)
        except Exception as exc:
            self.enabled = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[s3_store] S3 disabled ({self.last_error}). Using local disk.", flush=True)

    def _full_key(self, rel_key: str) -> str:
        clean = rel_key.lstrip("/")
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def status(self) -> dict[str, Any]:
        return {
            "configured": bool(self.bucket),
            "enabled": self.enabled,
            "bucket": self.bucket or None,
            "region": self.region if self.bucket else None,
            "auth_mode": getattr(self, "_auth_mode", None) if self.enabled else None,
            "error": self.last_error or None,
        }

    def presign_upload(self, rel_key: str, content_type: str = "video/mp4") -> dict[str, Any]:
        if not self.enabled or not self._client:
            raise RuntimeError("S3 is not enabled on this server.")
        key = self._full_key(rel_key)
        url = self._client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=900,  # 15 min upload window
        )
        return {"key": key, "upload_url": url, "expires_in": 900, "content_type": content_type}

    def presign_download(self, key: str, filename: str | None = None, content_type: str | None = None) -> str:
        if not self.enabled or not self._client:
            raise RuntimeError("S3 is not enabled on this server.")
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": key}
        if filename:
            params["ResponseContentDisposition"] = f'attachment; filename="{Path(filename).name}"'
        if content_type:
            params["ResponseContentType"] = content_type
        return self._client.generate_presigned_url("get_object", Params=params, ExpiresIn=self.presign_ttl)

    def download_file(self, key: str, local_path: Path) -> None:
        if not self.enabled or not self._client:
            raise RuntimeError("S3 is not enabled on this server.")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(self.bucket, key, str(local_path))

    def upload_file(self, local_path: Path, rel_key: str, content_type: str = "video/mp4") -> str:
        if not self.enabled or not self._client:
            raise RuntimeError("S3 is not enabled on this server.")
        key = self._full_key(rel_key)
        self._client.upload_file(
            str(local_path),
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )
        return key

    def delete_object(self, key: str | None) -> None:
        if not self.enabled or not self._client or not key:
            return
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            print(f"[s3_store] Failed deleting {key}: {exc}", flush=True)

    def object_exists(self, key: str) -> bool:
        if not self.enabled or not self._client or not key:
            return False
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:
            return False
