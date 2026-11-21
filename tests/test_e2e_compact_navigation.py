"""Offline regression checks for the compact MiniApp navigation in E2E.

The production runner performs I/O at import, so extract its JS expressions
from Python AST rather than executing the browser or reading live data.
"""
import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'ai_ops' / 'vk_e2e.py'


def navigation_javascript():
    tree = ast.parse(SCRIPT.read_text(encoding='utf-8'))
    names = {}
    wanted = {'JS_VISIBLE', 'JS_REVEAL_TABS', 'JS_TABS', 'JS_CLICK_TAB'}

    def get(expr):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        if isinstance(expr, ast.Name) and expr.id in names:
            return names[expr.id]
        if isinstance(expr, ast.Tuple):
            return tuple(get(x) for x in expr.elts)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod):
            return get(expr.left) % get(expr.right)
        raise AssertionError('Unexpected JS structure: ' + ast.dump(expr))

    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in wanted):
            names[node.targets[0].id] = get(node.value)
    assert wanted == names.keys()
    return names


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js not installed')
def test_real_js_reveals_menu_then_reopens_after_each_tab_click():
    scripts = navigation_javascript()
    js = r"""
const assert = require('node:assert/strict');
const JS_TABS = __LIST__;
const JS_CLICK_TAB = __CLICK__;

let menuOpen = false;
let menuClicks = 0;
let tabClicks = [];
let buttonAvailable = true;
const menu = {getClientRects: () => menuOpen ? [{}] : []};
const toggle = {
  getClientRects: () => [{}],
  click: () => {menuOpen = !menuOpen; menuClicks++;}
};
const tabs = ['Сегодня', 'Заметки', 'Скрытая'].map((label, index) => ({
  innerText: label,
  getClientRects: () => menuOpen && index < 2 ? [{}] : [],
  scrollIntoView: () => {},
  click: () => { tabClicks.push(label); menuOpen = false; }
}));
global.document = {
  querySelector: (selector) => selector === '.tabs' ? menu : null,
  getElementById: (id) => id === 'np-next-menu-button' && buttonAvailable ? toggle : null,
  querySelectorAll: (selector) => selector === '.tab' ? tabs : []
};
global.getComputedStyle = () => ({ visibility: 'visible' });

const listTabs = eval('(' + JS_TABS + ')');
const clickTab = eval('(' + JS_CLICK_TAB + ')');

// Initially the compact navigation hides .tabs: the test must open it.
assert.deepEqual(listTabs(), ['Сегодня', 'Заметки']);
assert.equal(menuOpen, true);
assert.equal(menuClicks, 1);
assert.equal(clickTab(0), true);
assert.equal(menuOpen, false);

// showTab collapses the menu, so each following click must reopen it.
assert.equal(clickTab(1), true);
assert.equal(menuOpen, false);
assert.deepEqual(tabClicks, ['Сегодня', 'Заметки']);
assert.equal(menuClicks, 2);

// Hidden tabs must not become accessible merely by DOM enumeration.
assert.deepEqual(listTabs(), ['Сегодня', 'Заметки']);
assert.equal(clickTab(2), false);

// Missing menu remains a failure; no synthetic toggle or visibility bypass.
menuOpen = false;
buttonAvailable = false;
assert.deepEqual(listTabs(), []);
assert.equal(clickTab(0), false);
console.log('COMPACT_NAV=PASS');
""".replace('__LIST__', json.dumps(scripts['JS_TABS'], ensure_ascii=False)) \
   .replace('__CLICK__', json.dumps(scripts['JS_CLICK_TAB'], ensure_ascii=False))
    done = subprocess.run(
        ['node', '-e', js], capture_output=True, text=True, timeout=15,
        check=False
    )
    assert done.returncode == 0, done.stderr
    assert 'COMPACT_NAV=PASS' in done.stdout


def test_empty_tab_set_is_reported_as_e2e_failure():
    code = SCRIPT.read_text(encoding='utf-8')
    assert 'if m.get("tabs", True) and not tabs:' in code
    assert 'вкладки MiniApp недоступны после открытия меню' in code
    assert 'R["ok"] = False' in code
    assert "menu_button: !!document.getElementById('np-next-menu-button')" in code
