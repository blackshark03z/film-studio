# Non-simulate halt-gate probe: engine._halt_gate(simulate=False) on a scratch project, no accounts, no browser.
import json, os, sys
from pathlib import Path
from muse_studio.core import parallel_pool_engine as ppe, send_halt
proj = Path(sys.argv[1])
eng = ppe.ParallelPoolEngine(account_manager=object(), client_factory=lambda m: None,
                             qc_evaluator=lambda *a, **k: {}, sync_ui=False, lease_registry=object())
r = eng._halt_gate(proj, simulate=False, clear_halt=False)
print(json.dumps({"module": ppe.__file__, "halt_path": str(send_halt.halt_path()),
                  "status": (r or {}).get("status"), "reason": ((r or {}).get("halted") or {}).get("reason"),
                  "HALTED_EXIT_CODE": send_halt.HALTED_EXIT_CODE}))
