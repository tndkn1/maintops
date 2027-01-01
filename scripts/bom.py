#!/usr/bin/env python3
"""maintops の SBOM と CBOM (CycloneDX 1.6 JSON) を書き出す (ADR 0004)。Python 3.10 以上で動かす。

    python3 -I scripts/bom.py sbom|cbom [-o FILE]    # 既定は標準出力。時刻は SOURCE_DATE_EPOCH

SBOM: 依存は標準ライブラリだけ。標準ライブラリにも OPTIONAL にもない import を見つけたら止まる。
CBOM: TLS は Python の ssl と OS の OpenSSL に任せているので、動かした環境で有効なスイートを読む。
"""

import argparse
import ast
import datetime
import json
import os
import pathlib
import platform
import re
import ssl
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "maintops"

# なくても動く依存: import の名前 → (配布物の名前, 説明)
OPTIONAL = {"yaml": ("PyYAML", "設定を YAML で書くときだけ使う。入れるのは利用者で、版は決めていない")}

# 暗号を自分で使うモジュール。import が増えたら CBOM に載せるまで止まる (TLS は urllib.request 経由なので含めない)
CRYPTO_MODULES = {"hashlib", "hmac", "secrets", "ssl", "crypt"}

# ssl の symmetric / digest の名前 → (名前, primitive, parameterSetIdentifier, mode, cryptoFunctions)
CIPHERS = {
    "aes-256-gcm": ("AES-256-GCM", "ae", "256", "gcm", ["encrypt", "decrypt"]),
    "aes-128-gcm": ("AES-128-GCM", "ae", "128", "gcm", ["encrypt", "decrypt"]),
    "aes-256-ccm": ("AES-256-CCM", "ae", "256", "ccm", ["encrypt", "decrypt"]),
    "aes-128-ccm": ("AES-128-CCM", "ae", "128", "ccm", ["encrypt", "decrypt"]),
    "chacha20-poly1305": ("ChaCha20-Poly1305", "ae", "256", None, ["encrypt", "decrypt"]),
    "aes-256-cbc": ("AES-256-CBC", "block-cipher", "256", "cbc", ["encrypt", "decrypt"]),
    "aes-128-cbc": ("AES-128-CBC", "block-cipher", "128", "cbc", ["encrypt", "decrypt"]),
    "sha1": ("HMAC-SHA1", "mac", "160", None, ["tag"]),
    "sha256": ("HMAC-SHA256", "mac", "256", None, ["tag"]),
    "sha384": ("HMAC-SHA384", "mac", "384", None, ["tag"]),
}


class BomError(Exception):
    pass


def version():
    m = re.search(r'^__version__ = "([^"]+)"$', (SRC / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not m:
        raise BomError("maintops/__init__.py に __version__ がない")
    return m.group(1)


def imported(src=SRC):
    """import している一番上のモジュール名 (自分の中の相対 import は除く)。"""
    out = set()
    for path in sorted(src.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
            if isinstance(node, ast.Import):
                out |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                out.add(node.module.split(".")[0])
    return out - {"maintops"}


def check_imports(mods):
    unknown = mods - set(sys.stdlib_module_names) - set(OPTIONAL)
    if unknown:
        raise BomError(f"SBOM に載せていない依存がある: {', '.join(sorted(unknown))}")
    crypto = mods & CRYPTO_MODULES
    if crypto:
        raise BomError(f"CBOM に載せていない暗号の使い方がある: {', '.join(sorted(crypto))}")


def library(kind, name, ver="", **extra):
    purl = f"pkg:{kind}/{name.lower()}" + (f"@{ver}" if ver else "")
    out = {"type": "library", "bom-ref": purl, "name": name, "purl": purl, **extra}
    if ver:
        out["version"] = ver
    return out


def python_runtime():
    return library(
        "generic",
        "python",
        platform.python_version(),
        description="実行環境。同梱せず OS のものを使う (3.9 以上)。版はこのファイルを作った環境のもの",
    )


def openssl():
    m = re.match(r"(\S+) (\S+)", ssl.OPENSSL_VERSION)
    return library(
        "generic",
        m.group(1),
        m.group(2),
        description="Python の ssl が使う TLS の実装。同梱せず OS のものを使う。版はこのファイルを作った環境のもの",
    )


def document(epoch, components, depends, provides, properties):
    ver = version()
    root = f"pkg:github/tndkn1/maintops@{ver}"
    deps = [{"ref": root, "dependsOn": depends}]
    deps += [{"ref": r, "provides": p} for r, p in provides.items()]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "timestamp": datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tools": {"components": [{"type": "application", "name": "scripts/bom.py"}]},
            "component": {
                "type": "application",
                "bom-ref": root,
                "name": "maintops",
                "version": ver,
                "purl": root,
                "licenses": [{"expression": "MIT OR Apache-2.0"}],
            },
            "properties": [{"name": f"maintops:{k}", "value": v} for k, v in properties],
        },
        "components": components,
        "dependencies": deps,
    }


def build_sbom(epoch):
    mods = imported()
    check_imports(mods)
    comps = [python_runtime(), openssl()]
    for mod in sorted(mods & set(OPTIONAL)):
        name, desc = OPTIONAL[mod]
        comps.append(library("pypi", name, scope="optional", description=desc))
    return document(epoch, comps, [c["bom-ref"] for c in comps], {}, [("sbom:bundled", "同梱している依存はない")])


def usable(cipher):
    """事前共有鍵と SRP は、maintops が鍵を設定しないので使われない。"""
    return not re.search("psk|srp", cipher["kea"] + cipher["auth"])


def build_cbom(epoch):
    check_imports(imported())
    used, suites = set(), {"1.3": [], "1.2": []}
    # urllib.request が https で使う既定の設定と同じもの
    ctx = ssl.create_default_context()
    if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
        raise BomError("証明書の検証が既定で有効になっていない")
    for c in filter(usable, ctx.get_ciphers()):
        algs = [a for a in (c["symmetric"], c["digest"]) if a]
        unknown = [a for a in algs if a not in CIPHERS]
        if unknown:
            raise BomError(f"{c['name']}: 表にないアルゴリズム: {', '.join(unknown)}")
        used.update(algs)
        suites["1.3" if c["protocol"] == "TLSv1.3" else "1.2"].append(
            {
                "name": c["name"],
                "identifiers": [f"0x{c['id'] >> 8 & 0xFF:02X}", f"0x{c['id'] & 0xFF:02X}"],
                "algorithms": [f"crypto/algorithm/{CIPHERS[a][0]}" for a in algs],
            }
        )
    comps = []
    for name, primitive, param, mode, funcs in (CIPHERS[a] for a in sorted(used)):
        props = {"primitive": primitive, "parameterSetIdentifier": param, "cryptoFunctions": funcs}
        if mode:
            props["mode"] = mode
        comps.append(
            {
                "type": "cryptographic-asset",
                "bom-ref": f"crypto/algorithm/{name}",
                "name": name,
                "cryptoProperties": {"assetType": "algorithm", "algorithmProperties": props},
            }
        )
    for ver, ss in suites.items():
        if ss:
            comps.append(
                {
                    "type": "cryptographic-asset",
                    "bom-ref": f"crypto/protocol/tls-{ver}",
                    "name": f"TLS {ver}",
                    "cryptoProperties": {
                        "assetType": "protocol",
                        "protocolProperties": {"type": "tls", "version": ver, "cipherSuites": ss},
                    },
                }
            )
    lib = openssl()
    return document(
        epoch,
        comps + [lib],
        [lib["bom-ref"]],
        {lib["bom-ref"]: [c["bom-ref"] for c in comps]},
        [
            ("cbom:use", "取得元と Slack への https のクライアント (urllib.request)。証明書とホスト名を検証する"),
            ("cbom:observed-on", f"{ssl.OPENSSL_VERSION} / Python {platform.python_version()}"),
            (
                "cbom:scope",
                "この環境で有効なもの。入れた先では OS の OpenSSL と設定で変わる (受け付ける TLS の版の下限も同じ)",
            ),
            (
                "cbom:not-covered",
                "鍵交換のグループ、証明書とハンドシェイクの署名、TLS の鍵導出のハッシュ、乱数 (Python の ssl から一覧を読めない)",
            ),
        ],
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("kind", choices=["sbom", "cbom"])
    ap.add_argument("-o", "--output", help="書き出す先 (既定は標準出力)")
    args = ap.parse_args(argv)
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH") or datetime.datetime.now(datetime.timezone.utc).timestamp())
    try:
        doc = {"sbom": build_sbom, "cbom": build_cbom}[args.kind](epoch)
    except BomError as e:
        print(f"bom.py: {e}", file=sys.stderr)
        return 1
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        pathlib.Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
