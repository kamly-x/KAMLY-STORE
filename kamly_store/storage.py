from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

import httpx


class StorageError(RuntimeError):
    """A safe, non-sensitive Supabase Storage error."""


class SupabaseStorage:
    def __init__(self, project_url: str, secret_key: str, bucket: str) -> None:
        self.base_url = project_url.rstrip("/") + "/storage/v1"
        self.bucket = bucket
        self._headers = {"apikey": secret_key}
        # New sb_secret keys belong in apikey; legacy service_role JWTs also use Bearer.
        if not secret_key.startswith("sb_secret_"):
            self._headers["Authorization"] = f"Bearer {secret_key}"
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10, read=120, write=120, pool=10),
            follow_redirects=False,
        )

    def _object_url(self, key: str, *, authenticated: bool = False) -> str:
        safe_key = quote(key.strip("/"), safe="/")
        safe_bucket = quote(self.bucket, safe="")
        visibility = "authenticated/" if authenticated else ""
        return f"{self.base_url}/object/{visibility}{safe_bucket}/{safe_key}"

    async def upload_file(self, local_path: Path, object_key: str, content_type: str) -> None:
        try:
            body = await asyncio.to_thread(local_path.read_bytes)
            response = await self._client.post(
                self._object_url(object_key),
                content=body,
                headers={**self._headers, "Content-Type": content_type, "x-upsert": "true"},
            )
            response.raise_for_status()
        except (OSError, httpx.HTTPError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", "network")
            raise StorageError(f"Supabase Storage upload failed ({status})") from None

    async def download_file(self, object_key: str, destination: Path) -> None:
        try:
            async with self._client.stream(
                "GET", self._object_url(object_key, authenticated=True), headers=self._headers
            ) as response:
                response.raise_for_status()
                with destination.open("wb") as output:
                    async for chunk in response.aiter_bytes(128 * 1024):
                        output.write(chunk)
        except (OSError, httpx.HTTPError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", "network")
            raise StorageError(f"Supabase Storage download failed ({status})") from None

    async def close(self) -> None:
        await self._client.aclose()
