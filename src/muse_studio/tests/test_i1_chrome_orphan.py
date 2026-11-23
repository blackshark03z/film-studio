"""Chrome orphan cleanup for one leased profile: fake process tables, fake kill, no real process, no browser."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio.core import chrome_orphan_guard as cog
from muse_studio.core import headless_muse_client as hmc
from muse_studio.core.chrome_orphan_guard import (
    ProcInfo,
    extract_user_data_dir,
    find_orphan_browsers,
    kill_orphan_profile_chrome,
)
from muse_studio.core.headless_muse_client import HeadlessMuseClient
from muse_studio.core.parallel_pool_engine import ParallelPoolEngine

SELF = 1000


def _cmd(udd: str, *, quoted: bool = False, headless: str = "--headless=new", pipe: bool = True,
         type_arg: str = "") -> str:
    parts = [r"C:\pw\chrome-win\chrome.exe"]
    parts.append(f'--user-data-dir="{udd}"' if quoted else f"--user-data-dir={udd}")
    if pipe:
        parts.append("--remote-debugging-pipe")
    if headless:
        parts.append(headless)
    if type_arg:
        parts.append(type_arg)
    return " ".join(parts)


@pytest.fixture
def roots(tmp_path):
    root = tmp_path / "profiles"
    (root / "acc_a").mkdir(parents=True)
    (root / "acc_b").mkdir()
    return root


def _killer():
    killed = []

    def kill(pid):
        killed.append(pid)
        return True

    return killed, kill


def _run(root, procs, account="acc_a"):
    killed, kill = _killer()
    n = kill_orphan_profile_chrome(root / account, profiles_root=root, owner_check=lambda: True,
                                   list_fn=lambda: procs, kill_fn=kill, self_pid=SELF)
    return n, killed


def test_extract_user_data_dir_forms():
    assert extract_user_data_dir(r"chrome.exe --user-data-dir=C:\a\b --x") == r"C:\a\b"
    assert extract_user_data_dir(r'chrome.exe --user-data-dir="C:\a b\c" --x') == r"C:\a b\c"
    assert extract_user_data_dir(r'chrome.exe "--user-data-dir=C:\a b\c" --x') == r"C:\a b\c"
    assert extract_user_data_dir("chrome.exe --headless") is None
    assert extract_user_data_dir("") is None


def test_matching_headless_pipe_orphan_is_killed(roots):
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_a")))]
    assert _run(roots, procs) == (1, [50])


def test_playwright_headless_shell_orphan_is_killed(roots):
    # Playwright's default headless=True launch runs chrome-headless-shell.exe, not chrome.exe.
    cmd = _cmd(str(roots / "acc_a"), headless="--headless").replace("chrome.exe", "chrome-headless-shell.exe")
    procs = [ProcInfo(51, 4, "chrome-headless-shell.exe", cmd)]
    assert _run(roots, procs) == (1, [51])


def test_same_named_process_on_another_profile_untouched(roots):
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_b")))]
    assert _run(roots, procs) == (0, [])


def test_renderer_child_not_targeted(roots):
    procs = [ProcInfo(51, 50, "chrome.exe", _cmd(str(roots / "acc_a"), type_arg="--type=renderer"))]
    assert _run(roots, procs) == (0, [])


def test_personal_chrome_without_pipe_untouched(roots):
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_a"), pipe=False))]
    assert _run(roots, procs) == (0, [])


def test_headed_playwright_window_untouched(roots):
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_a"), headless=""))]
    assert _run(roots, procs) == (0, [])


def test_other_process_name_untouched(roots):
    procs = [ProcInfo(50, 4, "msedge.exe", _cmd(str(roots / "acc_a")))]
    assert _run(roots, procs) == (0, [])


def test_descendant_of_self_untouched_two_level_chain(roots):
    cmd = _cmd(str(roots / "acc_a"))
    procs = [
        ProcInfo(SELF, 4, "python.exe", "python"),
        ProcInfo(200, SELF, "node.exe", "node driver"),
        ProcInfo(50, 200, "chrome.exe", cmd),
    ]
    assert _run(roots, procs) == (0, [])
    # the same browser under an unrelated parent is an orphan
    procs[2] = ProcInfo(50, 777, "chrome.exe", cmd)
    assert _run(roots, procs) == (1, [50])


def test_parent_cycle_does_not_hang(roots):
    cmd = _cmd(str(roots / "acc_a"))
    procs = [ProcInfo(50, 60, "chrome.exe", cmd), ProcInfo(60, 50, "node.exe", "node")]
    assert _run(roots, procs) == (0, [])  # parent 60 is present -> not abandoned; and no hang


def test_browser_with_live_unrelated_parent_untouched(roots):
    # Another lane's runner (python -> node driver) is still alive and collecting a result: never an orphan.
    cmd = _cmd(str(roots / "acc_a"))
    procs = [
        ProcInfo(SELF, 4, "python.exe", "python"),
        ProcInfo(300, 4, "python.exe", "other lane runner"),
        ProcInfo(301, 300, "node.exe", "node driver"),
        ProcInfo(50, 301, "chrome.exe", cmd),
    ]
    assert _run(roots, procs) == (0, [])
    # once that driver has exited, the same browser is an orphan
    assert _run(roots, [procs[0], procs[1], procs[3]]) == (1, [50])


def test_owner_lost_mid_loop_stops_kills(roots):
    killed, kill = _killer()
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_a"))),
             ProcInfo(51, 4, "chrome-headless-shell.exe", _cmd(str(roots / "acc_a")))]
    answers = iter([True, True, False])  # entry check, before kill #1, before kill #2
    n = kill_orphan_profile_chrome(roots / "acc_a", profiles_root=roots, owner_check=lambda: next(answers),
                                   list_fn=lambda: procs, kill_fn=kill, self_pid=SELF)
    assert (n, killed) == (1, [50])


def test_quoted_and_unquoted_and_case_differences(roots):
    upper = str(roots / "acc_a").upper()
    procs = [
        ProcInfo(50, 4, "CHROME.EXE", _cmd(str(roots / "acc_a"), quoted=True)),
        ProcInfo(51, 4, "chrome.exe", _cmd(upper)),
    ]
    n, killed = _run(roots, procs)
    if cog.os.name == "nt":
        assert (n, sorted(killed)) == (2, [50, 51])
    else:
        assert killed == [50]


def test_lease_not_verified_raises_and_never_kills(roots):
    killed, kill = _killer()
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_a")))]
    def boom():
        raise RuntimeError("registry unreadable")

    for check in (None, True, lambda: False, lambda: 1, lambda: "yes", boom):
        with pytest.raises(PermissionError):
            kill_orphan_profile_chrome(roots / "acc_a", profiles_root=roots, owner_check=check,
                                       list_fn=lambda: procs, kill_fn=kill, self_pid=SELF)
    assert killed == []


def test_profile_must_be_direct_child_of_root(roots, tmp_path):
    killed, kill = _killer()
    (roots / "acc_a" / "nested").mkdir()
    outside = tmp_path / "elsewhere" / "acc_a"
    outside.mkdir(parents=True)
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots)))]
    for bad in (roots, outside, roots / "acc_a" / "nested"):
        with pytest.raises(ValueError):
            kill_orphan_profile_chrome(bad, profiles_root=roots, owner_check=lambda: True,
                                       list_fn=lambda: procs, kill_fn=kill, self_pid=SELF)
    assert killed == []


def test_find_orphan_browsers_returns_only_matches(roots):
    procs = [ProcInfo(50, 4, "chrome.exe", _cmd(str(roots / "acc_a"))),
             ProcInfo(51, 4, "chrome.exe", _cmd(str(roots / "acc_b")))]
    assert [p.pid for p in find_orphan_browsers(roots / "acc_a", procs, self_pid=SELF)] == [50]


# ---- client._launch_profile_context -------------------------------------------------------------------------------

class _FakePw:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0
        self.chromium = SimpleNamespace(launch_persistent_context=self._launch)

    async def _launch(self, **kw):
        self.calls += 1
        r = self.results.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r


@pytest.fixture
def client_env(roots, monkeypatch):
    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(hmc.asyncio, "sleep", no_sleep)
    kills = []

    def fake_kill(profile_dir, *, profiles_root, owner_check):
        kills.append((Path(profile_dir), Path(profiles_root), owner_check()))
        return fake_kill.ret

    fake_kill.ret = 1
    monkeypatch.setattr(hmc, "kill_orphan_profile_chrome", fake_kill)
    client = HeadlessMuseClient(SimpleNamespace(profiles_dir=roots))
    args = {"user_data_dir": str(roots / "acc_a"), "headless": True}
    return client, args, kills, fake_kill


def _launch(client, pw, args, check):
    return asyncio.run(client._launch_profile_context(pw, args, "acc_a", check))


def test_launch_retry_after_orphan_kill_returns_second_context(client_env, roots):
    client, args, kills, _ = client_env
    pw = _FakePw([RuntimeError("profile in use"), "CTX2"])
    assert _launch(client, pw, args, lambda: True) == "CTX2"
    assert pw.calls == 2
    assert kills == [(roots / "acc_a", roots, True)]


def test_launch_success_never_checks_or_kills(client_env):
    client, args, kills, _ = client_env
    pw = _FakePw(["CTX"])
    called = []
    assert _launch(client, pw, args, lambda: called.append(1) or True) == "CTX"
    assert called == [] and kills == []


@pytest.mark.parametrize("check", [None, lambda: False, lambda: (_ for _ in ()).throw(RuntimeError("check boom"))])
def test_launch_without_lease_reraises_original_and_never_kills(client_env, check):
    client, args, kills, _ = client_env
    first = RuntimeError("original")
    pw = _FakePw([first, "CTX2"])
    with pytest.raises(RuntimeError) as ei:
        _launch(client, pw, args, check)
    assert ei.value is first and pw.calls == 1 and kills == []


def test_launch_nothing_killed_reraises_original_single_launch(client_env):
    client, args, kills, fake_kill = client_env
    fake_kill.ret = 0
    first = RuntimeError("original")
    pw = _FakePw([first, "CTX2"])
    with pytest.raises(RuntimeError) as ei:
        _launch(client, pw, args, lambda: True)
    assert ei.value is first and pw.calls == 1 and len(kills) == 1


def test_launch_retry_failure_propagates_once(client_env):
    client, args, kills, _ = client_env
    pw = _FakePw([RuntimeError("one"), RuntimeError("two"), "never"])
    with pytest.raises(RuntimeError, match="two"):
        _launch(client, pw, args, lambda: True)
    assert pw.calls == 2 and len(kills) == 1


def test_launch_lease_lost_during_cleanup_never_relaunches(client_env):
    client, args, kills, _ = client_env
    first = RuntimeError("original")
    pw = _FakePw([first, "CTX2"])
    # True: pre-cleanup check; True: recorded by fake_kill; False: re-check before the retry
    answers = iter([True, True, False])
    with pytest.raises(RuntimeError) as ei:
        _launch(client, pw, args, lambda: next(answers))
    assert ei.value is first and pw.calls == 1 and len(kills) == 1


# ---- engine._holds_profile_lease ----------------------------------------------------------------------------------

def _engine(*, lane=None, lane_mode_account=None, sim=()):
    eng = ParallelPoolEngine.__new__(ParallelPoolEngine)
    eng.lane = lane
    eng._lane_mode_account = lane_mode_account
    eng._sim_dispatch_ids = set(sim)
    return eng


class _Lane:
    def __init__(self, owned, read_only=False):
        self.owned = set(owned)
        self.read_only = read_only

    def owns(self, account_id):
        return account_id in self.owned


def test_broker_lane_mode_never_authorizes_cleanup():
    # The requested account alone is no proof of a live broker lease (stale lane): never clean up in lane mode.
    eng = _engine(lane_mode_account="acc_a")
    assert eng._holds_profile_lease("acc_a") is False
    assert eng._holds_profile_lease("acc_b") is False
    assert eng._may_hold_profile_lease() is False
    # Even with a writable LaneContext alongside, broker lane mode wins.
    eng2 = _engine(lane=_Lane(["acc_a"]), lane_mode_account="acc_a")
    assert eng2._holds_profile_lease("acc_a") is False
    assert eng2._may_hold_profile_lease() is False


def test_may_hold_lease_only_writable_lane_context():
    assert _engine()._may_hold_profile_lease() is False
    assert _engine(lane=_Lane(["acc_a"], read_only=True))._may_hold_profile_lease() is False
    assert _engine(lane=_Lane(["acc_a"]))._may_hold_profile_lease() is True


def test_owning_lane_is_rechecked_on_every_call():
    lane = _Lane(["acc_a"])
    eng = _engine(lane=lane)
    assert eng._holds_profile_lease("acc_a") is True
    lane.owned.discard("acc_a")  # lease lost / taken over by another lane
    assert eng._holds_profile_lease("acc_a") is False


def test_holds_lease_sim_id_never_qualifies():
    assert _engine(lane_mode_account="sim_1", sim=["sim_1"])._holds_profile_lease("sim_1") is False
    assert _engine(lane=_Lane(["sim_1"]), sim=["sim_1"])._holds_profile_lease("sim_1") is False


def test_holds_lease_no_lane_is_false():
    assert _engine()._holds_profile_lease("acc_a") is False


def test_holds_lease_read_only_lane_is_false():
    assert _engine(lane=_Lane(["acc_a"], read_only=True))._holds_profile_lease("acc_a") is False


def test_holds_lease_owning_lane_true_other_false():
    eng = _engine(lane=_Lane(["acc_a"]))
    assert eng._holds_profile_lease("acc_a") is True
    assert eng._holds_profile_lease("acc_b") is False


# ---- process-table parsing ----------------------------------------------------------------------------------------

def test_parse_process_rows_real_tabs():
    text = ("10\t1\tchrome-headless-shell.exe\tx --user-data-dir=D:\\p\\acc_a --headless\r\n"
            "11\t10\tchrome.exe\t\r\nbad line\nx\ty\tz\n12\t3\n")
    rows = cog.parse_process_rows(text)
    assert [(r.pid, r.ppid, r.name) for r in rows] == [(10, 1, "chrome-headless-shell.exe"), (11, 10, "chrome.exe")]
    assert rows[0].cmdline.endswith("--headless") and rows[1].cmdline == ""


def test_parse_process_rows_rejects_literal_backtick_t():
    # The old single-quoted PowerShell format emitted a literal "`t": such rows must not parse as fields.
    assert cog.parse_process_rows("10`t1`tchrome.exe`tcmd") == []


def test_ps_list_does_not_use_backtick_escapes():
    assert "`t" not in cog._PS_LIST and "[char]9" in cog._PS_LIST


@pytest.mark.skipif(not __import__("shutil").which("powershell"), reason="needs Windows PowerShell")
def test_ps_row_emits_real_tabs_on_synthetic_objects():
    # Runs only the row formatter on fake objects (no Get-CimInstance, no real process listed).
    import subprocess
    script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "@([pscustomobject]@{ProcessId=42; ParentProcessId=7; Name='chrome-headless-shell.exe'; "
              "CommandLine=('a --user-data-dir=D:\\x\\acc_' + [char]0x1EA1 + [char]13 + [char]10 + 'b' + [char]9 + 'c')}, "
              "[pscustomobject]@{ProcessId=43; ParentProcessId=42; Name='chrome.exe'; CommandLine=$null}) | "
              + cog._PS_ROW)
    proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr[-400:]
    rows = cog.parse_process_rows(proc.stdout)
    assert [(r.pid, r.ppid, r.name) for r in rows] == [(42, 7, "chrome-headless-shell.exe"), (43, 42, "chrome.exe")]
    assert rows[0].cmdline == "a --user-data-dir=D:\\x\\acc_\u1ea1 b c"
    assert extract_user_data_dir(rows[0].cmdline) == "D:\\x\\acc_\u1ea1"
    assert rows[1].cmdline == ""
