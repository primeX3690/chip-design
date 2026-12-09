#!/usr/bin/env python3
"""sandbox_mini_pytest.py -- a MINIMAL pytest stand-in for hosts where pytest cannot be installed (e.g. the offline build sandbox).

NOT a replacement for pytest: it implements only what tests/ uses (mark.parametrize / skipif, raises, approx, skip, fixture incl. yield-fixtures,
tmp_path, monkeypatch, capsys, module-level fixtures).  Run real pytest on your own machine; this exists so the regression can still be executed offline.

    python3 scripts/sandbox_mini_pytest.py tests/unit [-k substring] [-x]
"""
import contextlib, importlib.util, inspect, io, itertools, math, os, re, shutil, sys, tempfile, time, traceback, types

class Skipped(Exception):
    pass

class _Mark:
    def __init__(self): self.pm = []; self.skipifs = []
    def parametrize(self, names, values, **kw):
        def d(f):
            f.__dict__.setdefault("_params", []).append((names, list(values))); return f
        return d
    def skipif(self, cond, reason=""):
        def d(f):
            f.__dict__.setdefault("_skipifs", []).append((cond, reason)); return f
        return d
    def __getattr__(self, name):
        def d(*a, **k):
            if len(a) == 1 and callable(a[0]) and not k: return a[0]
            return lambda f: f
        return d

class _Approx:
    def __init__(self, v, rel=1e-6, abs=1e-12): self.v, self.rel, self.abs = v, rel, abs
    def __eq__(self, o):
        if isinstance(self.v, (list, tuple)): return len(o) == len(self.v) and all(_Approx(a, self.rel, self.abs) == b for a, b in zip(self.v, o))
        return math.isclose(o, self.v, rel_tol=self.rel, abs_tol=self.abs)
    def __repr__(self): return f"approx({self.v})"

class _Raises:
    def __init__(self, exc, match=None): self.exc, self.match, self.value = exc, match, None
    def __enter__(self): return self
    def __exit__(self, t, v, tb):
        if t is None: raise AssertionError(f"DID NOT RAISE {self.exc}")
        if not issubclass(t, self.exc): return False
        if self.match and not re.search(self.match, str(v)): raise AssertionError(f"exception text {v!r} does not match {self.match!r}")
        self.value = v; return True

def _fixture(*a, **k):
    def mark(f): f._is_fixture = True; return f
    if len(a) == 1 and callable(a[0]) and not k: return mark(a[0])
    return mark

pytest = types.ModuleType("pytest")
pytest.mark = _Mark(); pytest.approx = lambda v, rel=1e-6, abs=1e-12: _Approx(v, rel, abs); pytest.raises = lambda e, match=None: _Raises(e, match)
pytest.fixture = _fixture; pytest.Skipped = Skipped
def _skip(reason="", allow_module_level=False): raise Skipped(reason)
pytest.skip = _skip
pytest.fail = lambda msg="": (_ for _ in ()).throw(AssertionError(msg))
def _importorskip(name, *a, **k):
    try: return __import__(name, fromlist=["_"])
    except Exception: raise Skipped(f"cannot import {name}")
pytest.importorskip = _importorskip
sys.modules["pytest"] = pytest

class MonkeyPatch:
    def __init__(self): self.undo_l = []
    def setattr(self, t, n=None, v=None, raising=True):
        if isinstance(t, str): mod, _, at = t.rpartition("."); o = importlib_import(mod); n, v = at, n; t = o
        old = getattr(t, n, _MISSING); self.undo_l.append(lambda: setattr(t, n, old) if old is not _MISSING else delattr(t, n)); setattr(t, n, v)
    def delattr(self, t, n, raising=True):
        old = getattr(t, n, _MISSING)
        if old is not _MISSING: self.undo_l.append(lambda: setattr(t, n, old)); delattr(t, n)
    def setenv(self, k, v):
        old = os.environ.get(k); self.undo_l.append(lambda: os.environ.__setitem__(k, old) if old is not None else os.environ.pop(k, None)); os.environ[k] = str(v)
    def delenv(self, k, raising=True):
        old = os.environ.get(k)
        if old is not None: self.undo_l.append(lambda: os.environ.__setitem__(k, old)); del os.environ[k]
    def setitem(self, d, k, v):
        old = d.get(k, _MISSING); self.undo_l.append(lambda: d.__setitem__(k, old) if old is not _MISSING else d.pop(k, None)); d[k] = v
    def delitem(self, d, k, raising=True):
        if k in d: old = d[k]; self.undo_l.append(lambda: d.__setitem__(k, old)); del d[k]
    def chdir(self, p):
        old = os.getcwd(); self.undo_l.append(lambda: os.chdir(old)); os.chdir(str(p))
    def syspath_prepend(self, p):
        self.undo_l.append(lambda: sys.path.remove(str(p)) if str(p) in sys.path else None); sys.path.insert(0, str(p))
    def undo(self):
        for f in reversed(self.undo_l): f()
        self.undo_l = []
_MISSING = object()
def importlib_import(name): return __import__(name, fromlist=["_"])

class CapSys:
    def __init__(self): self.o, self.e = io.StringIO(), io.StringIO(); self._so, self._se = sys.stdout, sys.stderr; sys.stdout, sys.stderr = self.o, self.e
    def readouterr(self):
        r = types.SimpleNamespace(out=self.o.getvalue(), err=self.e.getvalue()); self.o.seek(0); self.o.truncate(); self.e.seek(0); self.e.truncate(); return r
    def close(self): sys.stdout, sys.stderr = self._so, self._se

def load(path):
    spec = importlib.util.spec_from_file_location(os.path.splitext(os.path.basename(path))[0] + "__t", path); m = importlib.util.module_from_spec(spec)
    sys.path.insert(0, os.path.dirname(path)); spec.loader.exec_module(m); return m

def run_test(fn, mod, params, cleanups):
    sig = inspect.signature(fn); kw = {}; cache = {}
    def get(name):
        if name in params: return params[name]
        if name in cache: return cache[name]
        if name == "tmp_path":
            import pathlib; d = tempfile.mkdtemp(prefix="mp_"); cleanups.append(lambda: shutil.rmtree(d, ignore_errors=True)); v = pathlib.Path(d)
        elif name == "monkeypatch": v = MonkeyPatch(); cleanups.append(v.undo)
        elif name in ("capsys", "capfd"): v = CapSys(); cleanups.append(v.close)
        elif name == "tmp_path_factory":
            import pathlib; v = types.SimpleNamespace(mktemp=lambda n, numbered=True: pathlib.Path(tempfile.mkdtemp(prefix="mpf_")))
        elif hasattr(mod, name) and getattr(getattr(mod, name), "_is_fixture", False):
            f = getattr(mod, name); fk = {p: get(p) for p in inspect.signature(f).parameters}
            if inspect.isgeneratorfunction(f):
                g = f(**fk); v = next(g); cleanups.append(lambda g=g: next(g, None))
            else: v = f(**fk)
        else: raise RuntimeError(f"unknown fixture {name!r}")
        cache[name] = v; return v
    for p in sig.parameters.values():
        if p.default is not inspect.Parameter.empty and p.name not in params and p.name not in ("tmp_path", "monkeypatch", "capsys"): continue
        kw[p.name] = get(p.name)
    return fn(**kw)

def expand(fn):
    groups = getattr(fn, "_params", [])
    if not groups: return [({}, "")]
    combos = []
    lists = []
    for names, vals in groups:
        ns = [n.strip() for n in names.split(",")] if isinstance(names, str) else list(names)
        lists.append([(dict(zip(ns, v if len(ns) > 1 else (v,))), repr(v)[:40]) for v in vals])
    for prod in itertools.product(*lists):
        d = {}; ids = []
        for x, i in prod: d.update(x); ids.append(i)
        combos.append((d, "[" + "-".join(ids) + "]"))
    return combos

def main(argv):
    paths = [a for a in argv if not a.startswith("-")]; kfilter = argv[argv.index("-k") + 1] if "-k" in argv else None
    if kfilter and kfilter in paths: paths.remove(kfilter)
    stop = "-x" in argv
    files = []
    for p in paths or ["tests"]:
        if os.path.isdir(p):
            for r, _, fs in os.walk(p):
                files += [os.path.join(r, f) for f in sorted(fs) if re.match(r"test_.*\.py$", f)]
        else: files.append(p)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, root)
    cf = os.path.join(root, "tests", "conftest.py")
    if os.path.exists(cf): load(cf)
    ok = fail = skip = 0; failures = []; t0 = time.time()
    for f in sorted(files):
        try: mod = load(os.path.abspath(f))
        except Skipped as e: skip += 1; print(f"{f}: SKIPPED module ({e})"); continue
        except Exception: fail += 1; failures.append((f, "import", traceback.format_exc())); print(f"{f}: IMPORT ERROR"); continue
        tests = [(n, o) for n, o in vars(mod).items() if n.startswith("test_") and callable(o) and not getattr(o, "_is_fixture", False)]
        for n, o in vars(mod).items():
            if n.startswith("Test") and inspect.isclass(o):
                inst = o()
                tests += [(f"{n}.{m}", getattr(inst, m)) for m in dir(o) if m.startswith("test_")]
        fo = fs = ff = 0; ft = time.time()
        for n, fn in tests:
            if kfilter and kfilter not in n: continue
            reason = next((r for c, r in getattr(fn, "_skipifs", []) if c), None)
            if reason is not None: fs += 1; continue
            for params, tid in expand(fn):
                cleanups = []
                try:
                    run_test(fn, mod, params, cleanups); fo += 1
                except Skipped: fs += 1
                except BaseException:
                    ff += 1; failures.append((f"{f}::{n}{tid}", "fail", traceback.format_exc()))
                    if stop: break
                finally:
                    for c in reversed(cleanups):
                        with contextlib.suppress(Exception): c()
        ok += fo; skip += fs; fail += ff
        print(f"{f}: {fo} passed, {ff} failed, {fs} skipped  ({time.time() - ft:.1f}s)", flush=True)
        if stop and ff: break
    for name, kind, tb in failures: print("=" * 70, "\nFAIL", name, "\n", tb[-1800:])
    print(f"\nSUMMARY: {ok} passed, {fail} failed, {skip} skipped in {time.time() - t0:.0f}s")
    return 1 if fail else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
