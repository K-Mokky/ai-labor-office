#!/usr/bin/env python3
"""업데이트 파일에 ML-DSA-65(FIPS 204) 서명을 붙인다.

앱(Mac Updater.swift, Windows updater.py)은 latest.json의 "signatures"를
내장 공개키로 검증한 뒤에만 설치한다. 서명 대상은 아래 메시지이고,
ML-DSA context는 CONTEXT다. 두 앱의 검증 코드와 반드시 같아야 한다.

    "<platform>\\n<version>\\n<sha512 hex of file>\\n"

    python3 tools/release_sign.py keygen               # 키 한 쌍 생성(한 번만)
    python3 tools/release_sign.py sign --version 3.4   # latest.json 작성 + 서명
    python3 tools/release_sign.py verify --tag v3.4    # 앱에 내장된 공개키로 검증(CI)

릴리스 순서: DMG·exe를 제자리에 둔다 → sign → latest.json 커밋 → 태그 푸시.
태그 워크플로는 verify가 통과해야 릴리스를 만든다.

개인키는 저장소 밖(KEY_PATH)에만 둔다. 잃어버리면 기존 앱이 새 버전을
자동 설치할 수 없으니 오프라인으로 백업해 둔다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import mldsa

CONTEXT = b"ai-labor-office/update/v1"
PLATFORMS = ("mac", "windows")
# Windows exe는 Windows에서만 빌드된다. 없으면 latest.json에서 빠지고, Windows 앱은
# "Windows 파일이 없습니다"로 설치를 건너뛴다. Mac DMG는 항상 있어야 한다.
REQUIRED = ("mac",)
ROOT = Path(__file__).resolve().parent.parent
KEY_PATH = Path(os.environ.get(
    "AI_LABOR_OFFICE_SIGNING_KEY",
    Path.home() / ".config" / "ai-labor-office" / "update-signing-mldsa65.pem",
))


def normalize_version(raw: str) -> str:
    stripped = raw.strip().lstrip("vV")
    parts = stripped.split(".")
    if not parts or not all(p.isdigit() for p in parts):
        raise SystemExit(f"버전 형식이 아니에요: {raw!r}")
    return ".".join(str(int(p)) for p in parts)


def message(platform: str, version: str, sha512_hex: str) -> bytes:
    return f"{platform}\n{version}\n{sha512_hex}\n".encode()


def sha512_file(path: Path) -> str:
    h = hashlib.sha512()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_key() -> mldsa.MLDSA65PrivateKey:
    try:
        key = serialization.load_pem_private_key(KEY_PATH.read_bytes(), password=None)
    except FileNotFoundError:
        raise SystemExit(f"개인키가 없어요: {KEY_PATH} (먼저 keygen)")
    if not isinstance(key, mldsa.MLDSA65PrivateKey):
        raise SystemExit(f"ML-DSA-65 키가 아니에요: {KEY_PATH}")
    return key


def keygen() -> None:
    if KEY_PATH.exists():
        raise SystemExit(f"이미 키가 있어요: {KEY_PATH} (덮어쓰면 기존 앱이 업데이트를 못 받아요)")
    key = mldsa.MLDSA65PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    print(f"개인키: {KEY_PATH}")
    print("공개키(base64, 앱에 내장):")
    print(base64.b64encode(key.public_key().public_bytes_raw()).decode())


def artifact_paths(version: str) -> dict[str, str]:
    return {
        "mac": f"release/AI-Labor-Office-{version}.dmg",
        "windows": "ai-labor-office-windows/release/AILaborOffice.exe",
    }


def embedded_public_key() -> mldsa.MLDSA65PublicKey:
    """앱에 실제로 들어간 공개키(Windows updater.py; Mac과 같은지는 테스트가 확인)."""
    sys.path.insert(0, str(ROOT / "ai-labor-office-windows" / "src"))
    from ai_labor_office.updater import UPDATE_CONTEXT, UPDATE_PUBLIC_KEY

    if UPDATE_CONTEXT != CONTEXT:
        raise SystemExit("앱과 도구의 서명 context가 달라요")
    return mldsa.MLDSA65PublicKey.from_public_bytes(UPDATE_PUBLIC_KEY)


def sign(latest_path: Path, new_version: str | None) -> None:
    key = load_key()
    if new_version:
        v = normalize_version(new_version)
        info = {"version": v, "tag": f"v{v}"}
        for platform, rel in artifact_paths(v).items():
            if (latest_path.parent / rel).is_file():
                info[platform] = rel
            elif platform in REQUIRED:
                raise SystemExit(f"{platform} 파일이 없어요: {rel}")
            else:
                print(f"{platform}: {rel} 없음 — latest.json에서 뺀다")
    else:
        info = json.loads(latest_path.read_text(encoding="utf-8"))
    if key.public_key().public_bytes_raw() != embedded_public_key().public_bytes_raw():
        raise SystemExit("개인키가 앱에 내장된 공개키와 짝이 아니에요")
    version = normalize_version(str(info.get("version") or info.get("tag") or ""))
    signatures: dict[str, str] = {}
    for platform in PLATFORMS:
        rel = info.get(platform)
        if not isinstance(rel, str) or not rel:
            if platform in REQUIRED:
                raise SystemExit(f"latest.json에 {platform} 경로가 없어요")
            continue
        artifact = latest_path.parent / rel
        if not artifact.is_file():
            raise SystemExit(f"{platform} 파일이 없어요: {artifact}")
        digest = sha512_file(artifact)
        sig = key.sign(message(platform, version, digest), context=CONTEXT)
        key.public_key().verify(sig, message(platform, version, digest), context=CONTEXT)
        signatures[platform] = base64.b64encode(sig).decode()
        print(f"{platform}: {rel} sha512={digest[:16]}…")
    info["signatures"] = signatures
    latest_path.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"서명 기록: {latest_path}")


def verify(latest_path: Path, tag: str | None) -> None:
    public = embedded_public_key()
    info = json.loads(latest_path.read_text(encoding="utf-8"))
    version = normalize_version(str(info.get("version") or ""))
    if tag and normalize_version(tag) != version:
        raise SystemExit(f"latest.json 버전 {version}이 태그 {tag}와 달라요 (sign --version 다시 실행)")
    signatures = info.get("signatures") if isinstance(info.get("signatures"), dict) else {}
    for platform in PLATFORMS:
        rel = info.get(platform)
        if not isinstance(rel, str) or not rel:
            if platform in REQUIRED:
                raise SystemExit(f"latest.json에 {platform} 경로가 없어요")
            continue
        artifact = latest_path.parent / rel
        if not artifact.is_file():
            raise SystemExit(f"{platform} 파일이 없어요: {rel}")
        try:
            sig = base64.b64decode(str(signatures.get(platform) or ""), validate=True)
            public.verify(sig, message(platform, version, sha512_file(artifact)), context=CONTEXT)
        except Exception:
            raise SystemExit(f"{platform} 서명이 없거나 맞지 않아요: {rel}")
        print(f"{platform}: 서명 확인 {rel}")


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen")
    p_sign = sub.add_parser("sign")
    p_sign.add_argument("--version", help="이 버전으로 latest.json을 새로 쓴 뒤 서명")
    p_sign.add_argument("latest", nargs="?", default=ROOT / "latest.json", type=Path)
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--tag")
    p_verify.add_argument("latest", nargs="?", default=ROOT / "latest.json", type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "keygen":
        keygen()
    elif args.cmd == "sign":
        sign(args.latest, args.version)
    else:
        verify(args.latest, args.tag)


if __name__ == "__main__":
    main(sys.argv[1:])
