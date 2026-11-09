import atexit
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Literal

from tests.manual.phase7_acceptance_models import AcceptanceFailure, OriginReceipt
from tests.manual.process_rss import audit_relay_origins


def root_binding(root: Path) -> str:
    return sha256(str(root.resolve()).encode()).hexdigest()


def _write_receipt(path: Path, root: Path, phase: Literal["created", "atexit"]) -> None:
    names = sha256()
    contents = sha256()
    count = 0
    result: Literal["PASS", "FAIL"] = "PASS"
    try:
        for origin in audit_relay_origins(root):
            identity = f"{origin.name}:{origin.path.relative_to(root)}\n".encode()
            names.update(identity)
            contents.update(identity)
            with origin.path.open("rb") as module:
                for chunk in iter(lambda: module.read(65536), b""):
                    contents.update(chunk)
            count += 1
    except AssertionError:
        result = "FAIL"
    receipt = OriginReceipt(
        phase=phase, result=result, pid=os.getpid(), root_binding=root_binding(root),
        module_count=count, origins_sha256=names.hexdigest(), bytes_sha256=contents.hexdigest(),
    )
    path.write_text(receipt.model_dump_json(), encoding="utf-8")


def register_origin_receipt(environment: Mapping[str, str]) -> None:
    selected = environment.get("PHASE7_ORIGIN_RECEIPT")
    if selected is not None:
        path = Path(selected)
        root = Path(environment["PHASE7_RELAY_PATH"]).resolve()
        _write_receipt(path.with_suffix(".created.json"), root, "created")
        atexit.register(_write_receipt, path, root, "atexit")


def read_origin_receipts(path: Path, root: Path, pid: int) -> tuple[OriginReceipt, OriginReceipt]:
    receipts = []
    for selected, phase in ((path.with_suffix(".created.json"), "created"), (path, "atexit")):
        if not selected.is_file() or selected.stat().st_size > 4096:
            raise AcceptanceFailure("origin_receipt")
        receipt = OriginReceipt.model_validate_json(selected.read_bytes())
        if (receipt.result != "PASS" or receipt.phase != phase or receipt.pid != pid
                or receipt.root_binding != root_binding(root) or receipt.module_count == 0):
            raise AcceptanceFailure("origin_receipt")
        receipts.append(receipt)
    created, final = receipts
    if final.module_count < created.module_count:
        raise AcceptanceFailure("origin_receipt")
    return created, final
