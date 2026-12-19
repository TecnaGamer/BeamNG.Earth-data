"""overture_appcode.py's gate-info builds the app's decision-archive vkey: its blockworker.init call must be the one
tools/build_decisions.py's _worker makes in the app tree (a stale call exited the gate on every tree, 2026-12-19)."""
import ast
import inspect
import os
from pathlib import Path
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
SRC = (TOOLS / 'overture_appcode.py').read_text(encoding='utf-8')


def init_call(tree):
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'init'
                and isinstance(n.func.value, ast.Name) and n.func.value.id == 'bw'):
            return n
    raise AssertionError('no bw.init call')


class InitCallTest(unittest.TestCase):
    def test_names_the_airports_mode_and_leaves_only_defaults_out(self):
        ns = {}
        exec(compile(ast.Module([n for n in ast.parse(SRC).body if isinstance(n, ast.Assign)
                                 and getattr(n.targets[0], 'id', '') == 'INIT_PARAMS'], []), 'x', 'exec'), ns)
        params = ns['INIT_PARAMS']
        call = init_call(ast.parse(SRC))
        self.assertEqual(ast.unparse(call.args[params.index('airports')]), 'bw.AIRPORTS_POINTER')
        self.assertLessEqual(len(params) - len(call.args), 1)
        self.assertEqual(params[-1], 'regional_poles')       # (the one parameter the call leaves to its default)

    def test_matches_the_app_tree_given(self):
        """BNGE_APP_TREE=<a BeamNG.Earth checkout>: INIT_PARAMS is its blockworker.init's parameters and the call is
        the one its tools/build_decisions.py _worker makes (the airports mode and every argument but the default)."""
        tree = os.environ.get('BNGE_APP_TREE')
        if not tree:
            self.skipTest('BNGE_APP_TREE not set')
        theirs = ast.parse(Path(tree, 'tools', 'build_decisions.py').read_text(encoding='utf-8'))
        worker = [n for n in ast.walk(theirs) if isinstance(n, ast.FunctionDef) and n.name == '_worker'][0]
        want = [ast.unparse(a) for a in init_call(worker).args]
        mine = [ast.unparse(a) for a in init_call(ast.parse(SRC)).args]
        self.assertEqual(mine, want)
        sys.path.insert(0, str(Path(tree, 'server')))
        import blockworker
        ns = {}
        exec(compile(ast.Module([n for n in ast.parse(SRC).body if isinstance(n, ast.Assign)
                                 and getattr(n.targets[0], 'id', '') == 'INIT_PARAMS'], []), 'x', 'exec'), ns)
        self.assertEqual(ns['INIT_PARAMS'], tuple(inspect.signature(blockworker.init).parameters))

class DemOrderTest(unittest.TestCase):
    def test_dem_release_is_set_before_any_server_module_is_imported(self):
        """mtrelease reads BNGE_DEM_CDN at its import (cdn and build_decisions import it): vkey_info must set it first, or the
        gate's vkey hashes the endpoint identity instead of the builder's pack identity (Codex P1, 2026-12-19)."""
        fn = [n for n in ast.walk(ast.parse(SRC)) if isinstance(n, ast.FunctionDef) and n.name == 'vkey_info'][0]
        first_import = min(n.lineno for n in ast.walk(fn) if isinstance(n, (ast.Import, ast.ImportFrom)))
        sets = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Constant) and n.value == 'BNGE_DEM_CDN']
        self.assertTrue(sets)
        self.assertLess(min(sets), first_import)


if __name__ == '__main__':
    unittest.main()
