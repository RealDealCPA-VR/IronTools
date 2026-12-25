from __future__ import annotations

import textwrap

from code_indexer.jsparse import js_module_name, parse_js, tokenize as js_tokenize
from code_indexer.pyparse import module_name_for, parse_python, resolve_relative
from code_indexer.textutil import expand_query, split_identifier, stem, synonyms, tokenize


def syms(fi):
    return {s.qualname: s for s in fi.symbols}


def ref_names(fi, kind=None):
    return [r.name for r in fi.refs if kind is None or r.kind == kind]


# ---------------------------------------------------------------------------- textutil

def test_split_identifier_handles_camel_snake_acronyms_digits():
    assert split_identifier("parseHTTPResponse2xx") == ("parse", "http", "response", "2", "xx")
    assert split_identifier("compute_order_total") == ("compute", "order", "total")
    assert split_identifier("__init__") == ("init",)
    assert split_identifier("XMLHttpRequest") == ("xml", "http", "request")
    assert split_identifier("$scope") == ("scope",)


def test_tokenize_stems_expands_abbreviations_and_keeps_joined_identifier():
    toks = tokenize("calculateCartTotals for the cfg")
    assert "calculat" in toks and "cart" in toks and "total" in toks
    assert "calculatecarttotals" in toks
    assert "the" not in toks and "for" not in toks
    assert "config" in tokenize("cfg")


def test_stem_is_consistent_across_inflections():
    assert stem("calculate") == stem("calculating") == stem("calculated")
    assert stem("categories") == "category"
    assert stem("class") == "class"


def test_synonyms_and_query_expansion_weights():
    assert "basket" in synonyms(stem("cart"))
    q = expand_query("remove cart item")
    assert q["remov"] == 1.0 if "remov" in q else q["remove"] == 1.0
    assert q["basket"] == 0.5
    assert "basket" not in expand_query("remove cart item", use_synonyms=False)


# ---------------------------------------------------------------------------- python

PY_SRC = textwrap.dedent('''
    """Module docstring."""
    from __future__ import annotations

    import os.path
    import json as j
    from . import sibling
    from ..core import base as core_base
    from .models import Item, Other as Renamed

    __all__ = ["Service", "helper"]

    LIMIT = 10


    def helper(x: int, *args, flag: bool = False, **kw) -> int:
        """Help with x."""
        # a comment inside helper
        return x + LIMIT


    @decorate
    class Service(core_base.Base, Renamed):
        """A service."""

        retries: int = 3

        def __init__(self, item: Item) -> None:
            self.item = item

        async def run(self, n):
            value = helper(n)
            value.bit_length()
            self.item.save()
            store = Store()
            store.put(value)
            os.path.join("a", "b")
            j.dumps({})
            return super().run(n)

        @property
        def name(self):
            def inner():
                return 1
            return inner()


    def _private():
        pass
''')


def test_python_symbols_signatures_docstrings_and_spans():
    fi = parse_python(PY_SRC, "pkg/sub/service.py")
    assert fi.module == "pkg.sub.service" and fi.lang == "python" and fi.error is None
    s = syms(fi)
    assert s[""].kind == "module" and s[""].docstring == "Module docstring."
    helper = s["helper"]
    assert helper.kind == "function"
    assert helper.signature == "def helper(x: int, *args, flag: bool=False, **kw) -> int"
    assert helper.docstring == "Help with x."
    assert "comment inside helper" in helper.comments
    assert helper.end_line > helper.line
    svc = s["Service"]
    assert svc.kind == "class" and svc.decorators == ["decorate"]
    assert svc.bases == ["core_base.Base", "Renamed"]
    assert s["Service.run"].kind == "method" and s["Service.run"].is_async
    assert s["Service.run"].parent == "Service"
    assert s["Service.retries"].kind == "attribute"
    assert s["Service.name"].decorators == ["property"]
    assert s["Service.name.inner"].kind == "function"
    assert s["LIMIT"].kind == "variable"
    assert not s["_private"].exported
    assert fi.all_names == ["Service", "helper"]


def test_python_imports_resolve_relative_and_aliases():
    fi = parse_python(PY_SRC, "pkg/sub/service.py")
    imps = {(i.module, i.name, i.alias) for i in fi.imports}
    assert ("os.path", None, "os") in imps
    assert ("json", None, "j") in imps
    assert ("pkg.sub", "sibling", "sibling") in imps
    assert ("pkg.core", "base", "core_base") in imps
    assert ("pkg.sub.models", "Other", "Renamed") in imps
    assert not any(i.module == "__future__" for i in fi.imports)


def test_python_references_scopes_locals_and_types():
    fi = parse_python(PY_SRC, "pkg/sub/service.py")
    run_refs = [r.name for r in fi.refs if r.scope == "Service.run"]
    assert "helper" in run_refs
    assert "self.item.save" in run_refs
    assert "Store.put" in run_refs          # local type inferred from `store = Store()`
    assert "?.bit_length" in run_refs       # unknown local receiver
    assert "os.path.join" in run_refs and "j.dumps" in run_refs
    assert "super.run" in run_refs
    assert "value" not in run_refs          # plain locals are not references
    init_refs = [r.name for r in fi.refs if r.scope == "Service.__init__"]
    assert "Item" in init_refs              # annotation reference
    assert "inner" in [r.name for r in fi.refs if r.scope == "Service.name"]
    inherit = ref_names(fi, "inherit")
    assert inherit == ["core_base.Base", "Renamed"]
    assert "LIMIT" in [r.name for r in fi.refs if r.scope == "helper"]


def test_python_param_annotation_types_drive_receiver_names():
    src = "def f(store: 'Store', other: Optional[Cache], x: int | None):\n    store.get()\n    other.put()\n    x.bit_length()\n"
    fi = parse_python(src, "m.py")
    names = ref_names(fi, "call")
    assert "Store.get" in names and "Cache.put" in names and "?.bit_length" in names


def test_python_syntax_error_is_reported_not_raised():
    fi = parse_python("def broken(:\n", "bad.py")
    assert fi.error and "syntax" in fi.error.lower()
    assert fi.symbols and fi.symbols[0].kind == "module"


def test_module_names_and_relative_resolution():
    assert module_name_for("src/pkg/__init__.py") == ("pkg", True)
    assert module_name_for("pkg/mod.py") == ("pkg.mod", False)
    assert module_name_for("lib/a/b.py") == ("a.b", False)
    assert resolve_relative("pkg.sub.mod", False, 1, "x") == "pkg.sub.x"
    assert resolve_relative("pkg.sub", True, 1, "x") == "pkg.sub.x"
    assert resolve_relative("pkg.sub.mod", False, 2, None) == "pkg"


# ---------------------------------------------------------------------------- javascript / typescript

def test_js_lexer_strips_comments_strings_templates_and_regex():
    src = r'''
    // call fake() in a comment
    /* block notReal() */
    const s = "string with call() inside";
    const t = `template ${realCall(1)} and ${ `nested ${deep()}` } text fake2()`;
    const re = /ab+c\/(x)/g;
    const ratio = total / count / 2;
    '''
    toks, comments = js_tokenize(src)
    kinds = {t.kind for t in toks}
    assert "regex" in kinds
    assert len(comments) == 2
    fi = parse_js(src, "a.js")
    calls = ref_names(fi, "call")
    assert "realCall" in calls and "deep" in calls
    assert "fake" not in calls and "notReal" not in calls and "fake2" not in calls


TS_SRC = '''
import Default, { named as alias, other } from './lib/util';
import * as ns from "../shared";
import type { Shape } from './types';
import './side-effect';
const fs = require('fs');
const { join } = require('path');

/**
 * Compute a thing.
 * @param x the input
 */
export async function compute<T>(x: number, opts?: Options): Promise<number> {
  const result = alias(x) + ns.helper(x);
  return other(result);
}

export const double = (n: number): number => n * 2;
const triple = function (n) { return n * 3; };

export default class Widget extends Base implements Shape {
  private size: number = 0;
  static create(): Widget { return new Widget(); }
  get area(): number { return this.size * this.size; }
  async render(target: Canvas): Promise<void> {
    target.draw(this.size);
    this.resize(2);
  }
  resize = (k: number) => { this.size *= k; };
}

export interface Options { verbose: boolean }
export type Id = string | number;
export enum Color { Red, Green }
export { triple, triple as thrice };
export * from './reexported';
export { thing as renamed } from './elsewhere';
'''


def test_ts_declarations_kinds_signatures_and_jsdoc():
    fi = parse_js(TS_SRC, "src/widget.ts")
    assert fi.lang == "typescript" and fi.module == "src/widget"
    s = syms(fi)
    comp = s["compute"]
    assert comp.kind == "function" and comp.is_async and comp.exported
    assert comp.docstring.startswith("Compute a thing.")
    assert "x: number" in comp.signature
    assert s["double"].kind == "function" and s["double"].exported
    assert s["triple"].kind == "function"
    w = s["Widget"]
    assert w.kind == "class" and w.bases[0] == "Base" and w.exported
    for m in ("Widget.create", "Widget.area", "Widget.render", "Widget.resize"):
        assert s[m].kind == "method", m
        assert s[m].parent == "Widget"
    assert s["Widget.render"].is_async
    assert s["Options"].kind == "interface"
    assert s["Id"].kind == "type"
    assert s["Color"].kind == "enum"


def test_ts_imports_exports_and_requires():
    fi = parse_js(TS_SRC, "src/widget.ts")
    imps = {(i.module, i.name, i.alias, i.kind) for i in fi.imports}
    assert ("./lib/util", "default", "Default", "esm") in imps
    assert ("./lib/util", "named", "alias", "esm") in imps
    assert ("../shared", "*", "ns", "esm") in imps
    assert ("./types", "Shape", "Shape", "esm") in imps
    assert any(i.module == "./side-effect" for i in fi.imports)
    assert ("fs", None, "fs", "require") in imps or any(i.module == "fs" and i.alias == "fs" for i in fi.imports)
    assert any(i.module == "path" and i.alias == "join" for i in fi.imports)
    assert any(i.kind == "export_all" and i.module == "./reexported" for i in fi.imports)
    assert any(i.kind == "reexport" and i.name == "thing" and i.alias == "renamed" for i in fi.imports)
    assert fi.exports["default"] == "Widget"
    assert fi.exports["thrice"] == "triple"
    assert fi.exports["compute"] == "compute"


def test_ts_call_sites_scopes_and_local_types():
    fi = parse_js(TS_SRC, "src/widget.ts")
    by_scope = {}
    for r in fi.refs:
        by_scope.setdefault(r.scope, []).append(r.name)
    assert {"alias", "ns.helper", "other"} <= set(by_scope["compute"])
    assert "Widget" in by_scope["Widget.create"]
    assert "Canvas.draw" in by_scope["Widget.render"]   # parameter type annotation
    assert "this.resize" in by_scope["Widget.render"]
    news = [r.name for r in fi.refs if r.kind == "new"]
    assert news == ["Widget"]


def test_commonjs_module_exports_and_named_function_exports():
    src = '''
    function a() { return b(); }
    function b() { return 1; }
    function hidden() {}
    exports.c = function () { return a(); };
    module.exports = { a, bee: b };
    '''
    fi = parse_js(src, "lib/index.js")
    assert fi.module == "lib"
    assert fi.exports.get("a") == "a" and fi.exports.get("bee") == "b"
    s = syms(fi)
    assert s["a"].exported and s["b"].exported and not s["hidden"].exported
    assert "b" in [r.name for r in fi.refs if r.scope == "a"]


def test_js_module_names():
    assert js_module_name("src/index.ts") == "src"
    assert js_module_name("src/cart.ts") == "src/cart"
    assert js_module_name("index.js") == "index"
    assert js_module_name("types.d.ts") == "types"


def test_js_division_is_not_mistaken_for_regex():
    src = "function f(a, b) { const x = a / b; const y = (a) / 2 / g(b); return x / y; }"
    fi = parse_js(src, "m.js")
    assert "g" in ref_names(fi, "call")
    assert syms(fi)["f"].end_line == 1


def test_jsx_and_object_method_shorthand_do_not_create_bogus_calls():
    src = '''
    const api = {
      load(id) { return fetchItem(id); },
      save: async (x) => persist(x),
    };
    '''
    fi = parse_js(src, "m.js")
    calls = ref_names(fi, "call")
    assert "fetchItem" in calls and "persist" in calls
    assert "load" not in calls


def test_unicode_identifiers_in_textutil():
    assert split_identifier("caféMenu") == ("café", "menu")
    toks = tokenize("café_price résumé")
    assert "café" in toks and "pric" in toks and "café_price" in toks and "résumé" in toks


def test_python_bom_windows_paths_and_root_init_relative():
    fi = parse_python("\ufeffdef hello():\n    return 1\n", r"src\pkg\mod.py")
    assert fi.error is None
    assert fi.path == "src/pkg/mod.py" and fi.module == "pkg.mod"
    assert "hello" in syms(fi)
    assert resolve_relative("__init__", True, 1, "models") == "models"
    assert resolve_relative("__init__", True, 1, None) == ""


def test_python_closure_local_type_comprehension_global_match_and_with():
    src = textwrap.dedent('''
        COUNT = 0
        __all__: list[str] = ["outer", "use_all"]


        def item():
            return 1


        def outer(store: InventoryStore):
            def inner():
                return store.add_item()
            return inner()


        def use_all(xs, payload):
            ys = [item for item in xs]
            COUNT = 1
            if False:
                global COUNT
            with InventoryStore() as ctx_store:
                ctx_store.get_item("a")
            match payload:
                case Item(sku):
                    return sku
            return item() + COUNT
    ''')
    fi = parse_python(src, "mod.py")
    assert fi.all_names == ["outer", "use_all"]
    assert not syms(fi)["item"].exported and syms(fi)["outer"].exported
    inner_refs = [r.name for r in fi.refs if r.scope == "outer.inner"]
    assert "InventoryStore.add_item" in inner_refs
    use_refs = [(r.name, r.kind) for r in fi.refs if r.scope == "use_all"]
    assert ("item", "call") in use_refs
    assert ("COUNT", "name") in use_refs
    assert ("InventoryStore.get_item", "call") in use_refs
    assert ("Item", "name") in use_refs
    assert all(name != "sku" for name, _ in use_refs)


def test_js_ts_return_types_semicolon_free_class_const_enum_and_generic_calls():
    src = textwrap.dedent('''
        export const makeArrow = (x: number): { a: number } => ({ a: x });

        export function makeObj(x: number): { a: number } {
          return helperA(x);
        }

        export function makeAllman(x: number): { a: number }
        {
          return helperB(x);
        }

        export function makeFn(): (x: number) => number {
          return helperC();
        }

        export class Cart {
          count = 0
          private label = "ok"
          addItem(x: string, target?: Store) {
            target.save(x)
            return helperD(x)
          }
          removeItem(x: string) {
            return x
          }
        }

        export const enum Color { Red, Green }

        export function run(a: number, b: number, c: number, d: number) {
          const ok = a < b && c > (d);
          const x = fetch<Color>(1);
          const exports = x;
          return ok ? exports : x;
        }

        const Sub = class extends Cart {
          extra() { return 1; }
        };
    ''')
    fi = parse_js(src, r"src\demo.ts")
    assert fi.path == "src/demo.ts" and fi.module == "src/demo"
    s = syms(fi)
    assert s["makeArrow"].kind == "function" and s["makeArrow"].exported
    assert s["makeObj"].end_line > s["makeObj"].line
    assert s["makeAllman"].end_line > s["makeAllman"].line
    assert s["makeFn"].end_line > s["makeFn"].line
    assert {"Cart.addItem", "Cart.removeItem"} <= set(s)
    assert s["Color"].kind == "enum" and s["Color"].exported
    assert "Sub" in s and s["Sub"].bases == ["Cart"]
    by_scope = {}
    for r in fi.refs:
        by_scope.setdefault(r.scope, []).append((r.name, r.kind))
    assert ("helperA", "call") in by_scope["makeObj"]
    assert ("helperB", "call") in by_scope["makeAllman"]
    assert ("helperC", "call") in by_scope["makeFn"]
    assert ("Store.save", "call") in by_scope["Cart.addItem"]
    assert ("helperD", "call") in by_scope["Cart.addItem"]
    assert ("fetch", "call") in by_scope["run"]
    assert all(name != "a" for name, kind in by_scope["run"] if kind == "call")
    assert "Cart" in ref_names(fi, "inherit")
    assert "default" not in fi.exports


def test_js_lexer_jsx_tags_postfix_div_template_regex_and_crlf_strings():
    jsx = "export function App() {\n  return <div><Btn onClick={() => foo()} /><span>{bar()}</span></div>;\n}\n"
    fi1 = parse_js(jsx, "app.tsx")
    assert {"foo", "bar"} <= set(ref_names(fi1, "call"))

    jsx2 = "export function App() {\n  return <a>{foo()}</a><b>{bar()}</b>;\n}\n"
    fi2 = parse_js(jsx2, "app.tsx")
    assert {"foo", "bar"} <= set(ref_names(fi2, "call"))

    div_src = "function f(i) { const r = i++ / getVal() / 2; return r; }\n"
    assert "getVal" in ref_names(parse_js(div_src, "d.js"), "call")

    tmpl_src = 'function f(x) { const s = `a ${/foo"bar/.test(x)} b`; return afterCall(); }\n'
    assert "afterCall" in ref_names(parse_js(tmpl_src, "t.js"), "call")

    for eol in ("\n", "\r\n"):
        s = f'const msg = "hello \\{eol}world";{eol}function after() {{{eol}  return 1;{eol}}}{eol}'
        fi = parse_js(s, "lines.js")
        assert syms(fi)["after"].line == 3
