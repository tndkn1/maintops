#!/usr/bin/env python3
"""scripts/bom.py の試験。python3 -I scripts/test_bom.py"""

import importlib.util
import pathlib
import sys
import tempfile
import unittest

_spec = importlib.util.spec_from_file_location("bom", pathlib.Path(__file__).resolve().parent / "bom.py")
bom = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bom)


class BomTest(unittest.TestCase):
    def test_imports_are_found(self):
        with tempfile.TemporaryDirectory() as d:
            src = pathlib.Path(d)
            (src / "a.py").write_text("import os.path\nfrom . import b\ndef f():\n    from requests.x import y\n")
            self.assertEqual(bom.imported(src), {"os", "requests"})

    def test_unlisted_dependency_stops(self):
        bom.check_imports({"json", "yaml"})
        for mod in ("requests", "hashlib"):
            with self.subTest(mod=mod), self.assertRaises(bom.BomError):
                bom.check_imports({mod})

    def test_no_dangling_refs(self):
        for build in (bom.build_sbom, bom.build_cbom):
            doc = build(0)
            defined = {c["bom-ref"] for c in doc["components"]} | {doc["metadata"]["component"]["bom-ref"]}
            used = set()
            for d in doc["dependencies"]:
                used |= {d["ref"], *d.get("dependsOn", []), *d.get("provides", [])}
            for c in doc["components"]:
                for s in c.get("cryptoProperties", {}).get("protocolProperties", {}).get("cipherSuites", []):
                    used |= set(s["algorithms"])
            self.assertEqual(used - defined, set())

    def test_cbom_has_tls13(self):
        suites = {
            s["name"]: s["identifiers"]
            for c in bom.build_cbom(0)["components"]
            for s in c.get("cryptoProperties", {}).get("protocolProperties", {}).get("cipherSuites", [])
        }
        self.assertEqual(suites["TLS_AES_256_GCM_SHA384"], ["0x13", "0x02"])
        self.assertFalse([n for n in suites if "PSK" in n or "SRP" in n])

    def test_same_epoch_gives_same_document(self):
        self.assertEqual(bom.build_sbom(0), bom.build_sbom(0))
        self.assertEqual(bom.build_sbom(0)["metadata"]["timestamp"], "1970-01-01T00:00:00Z")


if __name__ == "__main__":
    sys.exit(unittest.main())
