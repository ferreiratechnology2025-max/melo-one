from __future__ import annotations

import base64
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path


class ProviderSecretError(RuntimeError):
    pass


if os.name == "nt":
    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


class ProviderSecretStore:
    """Backend-only credential storage protected by the current Windows user."""

    VERSION = 1

    def __init__(self, path: Path):
        self.path = Path(path)

    def has(self, profile_id: str) -> bool:
        return profile_id in self._load()

    def get(self, profile_id: str) -> str | None:
        encoded = self._load().get(profile_id)
        if not encoded:
            return None
        try:
            return self._unprotect(base64.b64decode(encoded)).decode("utf-8")
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            raise ProviderSecretError("não foi possível ler a credencial protegida") from exc

    def set(self, profile_id: str, value: str | None) -> None:
        values = self._load()
        if value:
            values[profile_id] = base64.b64encode(self._protect(value.encode("utf-8"))).decode("ascii")
        else:
            values.pop(profile_id, None)
        self._save(values)

    def _load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            values = raw.get("credentials", {})
            if raw.get("version") != self.VERSION or not isinstance(values, dict):
                raise ValueError("unsupported provider secret store")
            return {str(key): str(value) for key, value in values.items()}
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise ProviderSecretError("não foi possível ler o armazenamento seguro de credenciais") from exc

    def _save(self, values: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps({"version": self.VERSION, "credentials": values}, indent=2) + "\n", encoding="utf-8")
        try:
            os.replace(temporary, self.path)
        finally:
            if temporary.exists():
                temporary.unlink()

    @staticmethod
    def _protect(value: bytes) -> bytes:
        if os.name != "nt":
            raise ProviderSecretError("chaves diretas exigem o armazenamento seguro do Windows")
        return _dpapi(value, protect=True)

    @staticmethod
    def _unprotect(value: bytes) -> bytes:
        if os.name != "nt":
            raise ProviderSecretError("chaves diretas exigem o armazenamento seguro do Windows")
        return _dpapi(value, protect=False)


def _dpapi(value: bytes, *, protect: bool) -> bytes:
    buffer = ctypes.create_string_buffer(value)
    source = _DataBlob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    target = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if protect:
        function.argtypes = [ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob), wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
        function.restype = wintypes.BOOL
        ok = function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    else:
        function.argtypes = [ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob), wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
        function.restype = wintypes.BOOL
        ok = function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    if not ok:
        raise OSError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)
