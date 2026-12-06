"""Private host identity persistence. No private key is returned in API payloads."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .validation import BridgeError, device_id, json_bytes, require, strict_json, timestamp


class WindowsSecurityAPI:
    """Narrow Win32 handle API. No shell, key bytes or security-descriptor logging."""
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.security = ctypes.WinDLL("advapi32", use_last_error=True)
        pointer = ctypes.c_void_p
        self.kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                           pointer, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.kernel.CreateFileW.restype = wintypes.HANDLE
        self.kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                            pointer, wintypes.DWORD]
        self.kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
        self.kernel.GetCurrentProcess.argtypes = []
        self.kernel.GetCurrentProcess.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.kernel.LocalFree.argtypes = [pointer]
        self.kernel.LocalFree.restype = pointer
        self.security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                   ctypes.POINTER(wintypes.HANDLE)]
        self.security.OpenProcessToken.restype = wintypes.BOOL
        self.security.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, pointer,
                                                      wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        self.security.GetTokenInformation.restype = wintypes.BOOL
        self.security.ConvertSidToStringSidW.argtypes = [pointer, ctypes.POINTER(wintypes.LPWSTR)]
        self.security.ConvertSidToStringSidW.restype = wintypes.BOOL
        self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(pointer), ctypes.POINTER(wintypes.DWORD)]
        self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        self.security.GetSecurityDescriptorDacl.argtypes = [pointer, ctypes.POINTER(wintypes.BOOL),
                                                           ctypes.POINTER(pointer), ctypes.POINTER(wintypes.BOOL)]
        self.security.GetSecurityDescriptorDacl.restype = wintypes.BOOL
        self.security.SetSecurityInfo.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
                                                  pointer, pointer, pointer, pointer]
        self.security.SetSecurityInfo.restype = wintypes.DWORD

    def open_nofollow(self, path):
        # READ_CONTROL | WRITE_DAC | FILE_READ_ATTRIBUTES; refuse delete/rename sharing.
        handle = self.kernel.CreateFileW(str(path), 0x20000 | 0x40000 | 0x80, 3,
                                        None, 3, 0x00200000 | 0x02000000, None)
        require(handle not in (None, ctypes.c_void_p(-1).value), "credential_permissions_unavailable")
        return handle

    def attributes(self, handle):
        class AttributeTag(ctypes.Structure):
            _fields_ = [("attributes", wintypes.DWORD), ("reparse_tag", wintypes.DWORD)]
        info = AttributeTag()
        require(bool(self.kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info),
                                                             ctypes.sizeof(info))),
                "credential_permissions_unavailable")
        return info.attributes

    def current_sid(self):
        token = wintypes.HANDLE()
        require(bool(self.security.OpenProcessToken(self.kernel.GetCurrentProcess(), 8, ctypes.byref(token))),
                "credential_permissions_unavailable")
        try:
            size = wintypes.DWORD()
            self.security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            require(size.value > 0, "credential_permissions_unavailable")
            data = ctypes.create_string_buffer(size.value)
            require(bool(self.security.GetTokenInformation(token, 1, data, size, ctypes.byref(size))),
                    "credential_permissions_unavailable")
            sid = ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            require(bool(self.security.ConvertSidToStringSidW(sid, ctypes.byref(text))),
                    "credential_permissions_unavailable")
            try:
                return text.value
            finally:
                self.kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        finally:
            self.kernel.CloseHandle(token)

    def replace_protected_dacl(self, handle, sddl):
        descriptor = ctypes.c_void_p()
        require(bool(self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None)), "credential_permissions_unavailable")
        try:
            present, defaulted = wintypes.BOOL(), wintypes.BOOL()
            dacl = ctypes.c_void_p()
            require(bool(self.security.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present),
                ctypes.byref(dacl), ctypes.byref(defaulted))) and bool(present.value) and bool(dacl.value),
                "credential_permissions_unavailable")
            # One atomic DACL replacement on the checked handle, protected against inheritance.
            result = self.security.SetSecurityInfo(handle, 1, 0x4 | 0x80000000,
                                                   None, None, dacl, None)
            require(result == 0, "credential_permissions_unavailable")
        finally:
            self.kernel.LocalFree(descriptor)

    def close(self, handle):
        self.kernel.CloseHandle(handle)


def protect(path: Path, *, directory: bool = False, windows=None, api=None) -> None:
    windows = os.name == "nt" if windows is None else windows
    if windows:
        handle = None
        try:
            api = WindowsSecurityAPI() if api is None else api
            handle = api.open_nofollow(path)
            attributes = api.attributes(handle)
            require(not (attributes & 0x400) and bool(attributes & 0x10) == directory,
                    "unsafe_identity_path")
            sid = api.current_sid()
            require(isinstance(sid, str), "credential_permissions_unavailable")
            require(re.fullmatch(r"S-1-[0-9-]+", sid) is not None, "credential_permissions_unavailable")
            inheritance = "OICI" if directory else ""
            api.replace_protected_dacl(handle, f"D:P(A;{inheritance};FA;;;{sid})")
        except BridgeError:
            raise
        except (OSError, ValueError, TypeError, AttributeError):
            raise BridgeError("credential_permissions_unavailable") from None
        finally:
            if handle is not None:
                api.close(handle)
    else:
        require(not path.is_symlink(), "unsafe_identity_path")
        path.chmod(0o700 if directory else 0o600)


class IdentityStore:
    def __init__(self, home: Path, protector=protect):
        self.home = home.absolute()
        self.protector = protector
        require(not self.home.is_symlink(), "unsafe_agent_home")
        require(not any(parent.is_symlink() for parent in self.home.parents), "unsafe_agent_home")
        require(not any(getattr(os.lstat(parent), "st_file_attributes", 0) & 0x400
                        for parent in self.home.parents), "unsafe_agent_home")
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        protector(self.home, directory=True)

    def write_new(self, name: str, data: bytes):
        path = self.home / name
        require(path.parent == self.home and not path.is_symlink(), "unsafe_identity_path")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                self.protector(path)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError:
            raise BridgeError("identity_already_exists") from None

    def create_csr(self, thing_name: str) -> bytes:
        device_id(thing_name)
        key = ec.generate_private_key(ec.SECP256R1())
        self.write_new("private-key.pem", key.private_bytes(serialization.Encoding.PEM,
                       serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        request = x509.CertificateSigningRequestBuilder().subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, thing_name)])
        ).sign(key, hashes.SHA256())
        return request.public_bytes(serialization.Encoding.PEM)

    def install(self, certificate: dict, metadata: dict):
        """Readiness marker is written last. A failed enrolment cannot start MQTT."""
        thing = metadata["thing_name"]
        require(certificate.get("thing_name") == thing, "certificate_identity_mismatch")
        try:
            require(isinstance(certificate.get("certificate_id"), str) and
                    re.fullmatch(r"[0-9a-f]{64}", certificate["certificate_id"]) is not None
                    and isinstance(certificate.get("policy_name"), str), "invalid_certificate")
            cert = x509.load_pem_x509_certificate(certificate["certificate_pem"].encode("ascii"))
            key = serialization.load_pem_private_key((self.home / "private-key.pem").read_bytes(), None)
            require(cert.public_key().public_bytes(serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo) == key.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo),
                    "certificate_key_mismatch")
            names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
            require(len(names) == 1 and names[0].value == thing, "certificate_identity_mismatch")
            chain = certificate["ca_chain_pem"]
            require(isinstance(chain, list) and chain, "invalid_certificate")
            for pem in chain:
                x509.load_pem_x509_certificate(pem.encode("ascii"))
            require(timestamp(certificate["issued_at"]) < timestamp(certificate["not_after"]),
                    "invalid_certificate")
            require(timestamp(certificate["not_after"]) == cert.not_valid_after_utc,
                    "invalid_certificate")
        except (KeyError, ValueError, TypeError, UnicodeError):
            raise BridgeError("invalid_certificate") from None
        self.write_new("certificate.pem", certificate["certificate_pem"].encode("ascii"))
        self.write_new("ca-chain.pem", "\n".join(chain).encode("ascii"))
        safe = dict(metadata, certificate_not_after=certificate["not_after"])
        # Explicit allowlist prevents bootstrap/device tokens being persisted accidentally.
        require(set(safe) == {"thing_name", "iot", "endpoints", "certificate_not_after"},
                "invalid_identity_metadata")
        self.write_new("identity.json", json_bytes(safe))

    def load(self) -> dict:
        path = self.home / "identity.json"
        require(path.is_file() and not path.is_symlink(), "identity_unavailable")
        for name in ("private-key.pem", "certificate.pem", "ca-chain.pem", "identity.json"):
            item = self.home / name
            require(item.is_file() and not item.is_symlink(), "identity_unavailable")
            self.protector(item)
        return strict_json(path.read_bytes(), 65536)
