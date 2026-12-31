import time

import pytest

from scope.outline import outline


def test_python_lists_definitions_and_nests_methods():
    src = "import os\n\nclass Cart:\n    def total(self, tax):\n        x = 1\n        return x\n"
    assert outline("cart.py", src) == ["class Cart", " def total(self, tax)"]


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        ("a.ts", "export async function load(id: string) {\n  const x = go(id)\n}", "load"),
        ("a.go", "package main\nfunc (s *Srv) Run() error {", "Run"),
        ("a.rs", "pub(crate) async fn poll(x: u8) {", "poll"),
        ("A.java", "  private static int parse(String s) {", "parse"),
        ("a.sql", "create table users (\n id int\n);", "users"),
        ("Dockerfile", "FROM python:3.12\nRUN x\nHEALTHCHECK CMD curl localhost", "HEALTHCHECK"),
    ],
)
def test_languages(path, source, expected):
    assert expected in "\n".join(outline(path, source))


def test_js_function_locals_are_not_signatures():
    src = "export function f() {\n  const hash = createHash('x')\n}\nconst g = () => 1\n"
    assert outline("a.js", src) == ["export function f()", "const g = () => 1"]


@pytest.mark.parametrize("path", ["config.yaml", "app.toml", ".env.example", "settings.json"])
def test_config_values_never_reach_the_outline(path):
    joined = "\n".join(outline(path, 'api_key: "hunter2"\nDB_PASSWORD=hunter2\n"token": "hunter2"'))
    assert "hunter2" not in joined
    assert "api_key" in joined and "DB_PASSWORD" in joined and "token" in joined


def test_unknown_language_falls_back_to_first_lines():
    assert outline("notes.xyz", "\nfirst\n\nsecond\n") == ["first", "second"]


def test_long_files_are_capped():
    src = "\n".join(f"def f{i}(): pass" for i in range(500))
    assert len(outline("big.py", src, max_items=40)) == 40


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("app/config.py", 'TOKEN = "hunter2"\n'),
        ("config.js", "module.exports = {\n  password: 'hunter2',\n}\n"),
        ("keys.h", '#define API_KEY "hunter2"\n'),
        ("keys.ts", 'export const API_KEY = "hunter2"\n'),
        ("deploy/env.prod", "export TOKEN=hunter2\n"),
        ("web.config", '<add key="db" value="hunter2" />\n'),
        ("tsconfig.jsonc", '{\n  "token": "hunter2"\n}\n'),
        ("tls.yaml", "cert: |\n  MIIhunter2==\n  hunter2=\n"),
        ("list.yaml", "tokens:\n  [hunter2]\n"),
    ],
)
def test_literal_values_stay_out_of_the_map(path, source):
    assert "hunter2" not in "\n".join(outline(path, source))


def test_hostile_spacing_does_not_stall():
    start = time.monotonic()
    outline("A.java", ("public" + " " * 190 + "x\n") * 2000)
    assert time.monotonic() - start < 2  # was about 30 seconds
