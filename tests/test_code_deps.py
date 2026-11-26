import json
import shutil
import subprocess
import sys

import pytest

from conftest import REPO
from scripts import code_deps as cd
from scripts.common import HarnessError


def tree(root, files: dict):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def flutter(tmp_path):
    return tree(tmp_path / "flutter", {
        "pubspec.yaml": "name: shop_app\ndescription: demo\n",
        "packages/ui_kit/pubspec.yaml": "name: 'ui_kit'\n",
        "packages/ui_kit/lib/button.dart": "class Button {}\n",
        "lib/main.dart": "import 'package:flutter/material.dart';\n"
                         "import 'package:shop_app/features/home/presentation/home_screen.dart';\n",
        "lib/core/network/api_client.dart": "import 'dart:io';\nimport 'package:http/http.dart' as http;\n"
                                            "export 'api_errors.dart';\npart 'api_client.g.dart';\n",
        "lib/core/network/api_client.g.dart": "part of 'api_client.dart';\n",
        "lib/core/network/api_errors.dart": "class ApiError {}\n",
        "lib/core/network/web_client.dart": "class WebClient {}\n",
        "lib/features/cart/data/cart_repository.dart": "import 'package:shop_app/core/network/api_client.dart';\n",
        "lib/features/cart/presentation/cart_page.dart": "import '../data/cart_repository.dart';\n"
                                                         "import 'package:ui_kit/button.dart';\n// import 'gone.dart';\n",
        "lib/features/cart/presentation/cart_view_model.dart": "import \"../data/cart_repository.dart\";\n",
        "lib/features/profile/profile_screen.dart":
            "import 'package:shop_app/core/network/api_client.dart'\n"
            "    if (dart.library.html) 'package:shop_app/core/network/web_client.dart';\n"
            "import '../../../outside.dart';\n",
        "lib/features/home/presentation/home_screen.dart":
            "import 'package:shop_app/features/cart/presentation/cart_page.dart';\n",
        "ios/Runner/AppDelegate.swift": "import UIKit\n",
        "build/generated.dart": "import 'package:shop_app/main.dart';\n",
        ".dart_tool/x.dart": "import 'package:shop_app/main.dart';\n",
    })


def test_flutter_graph_and_impact(flutter):
    graph = cd.scan(flutter)
    assert graph["listing"] == "os.walk" and graph["dart_packages"] == {"shop_app": ".", "ui_kit": "packages/ui_kit"}
    imports = graph["imports"]
    assert imports["lib/core/network/api_client.dart"] == ["lib/core/network/api_client.g.dart",
                                                           "lib/core/network/api_errors.dart"]
    assert imports["lib/features/cart/presentation/cart_page.dart"] == [
        "lib/features/cart/data/cart_repository.dart", "packages/ui_kit/lib/button.dart"]
    assert imports["lib/features/profile/profile_screen.dart"] == ["lib/core/network/api_client.dart",
                                                                   "lib/core/network/web_client.dart"]
    assert "build/generated.dart" not in imports and ".dart_tool/x.dart" not in imports
    assert graph["unsupported"] == [{"file": "ios/Runner/AppDelegate.swift", "reason": cd.SWIFT_REASON}]
    assert any("Swift" in item for item in graph["limitations"]) and cd.LIMITATIONS["dart"] in graph["limitations"]
    assert graph["stats"]["by_language"] == {"dart": 11}

    result = cd.impact(graph, ["lib/core/network/api_client.dart"])["components"][0]
    assert result["direct_importers"] == ["lib/features/cart/data/cart_repository.dart",
                                          "lib/features/profile/profile_screen.dart"]
    assert result["transitive_dependents"] == [
        "lib/features/cart/data/cart_repository.dart", "lib/features/cart/presentation/cart_page.dart",
        "lib/features/cart/presentation/cart_view_model.dart", "lib/features/home/presentation/home_screen.dart",
        "lib/features/profile/profile_screen.dart", "lib/main.dart"]
    assert result["modules"] == ["cart", "home", "lib", "profile"]
    assert result["screens"] == ["lib/features/cart/presentation/cart_page.dart",
                                 "lib/features/home/presentation/home_screen.dart", "lib/features/profile/profile_screen.dart"]
    assert result["counts"] == {"matched_files": 1, "direct_importers": 2, "transitive_dependents": 6, "modules": 4, "screens": 3}

    folder = cd.impact(flutter, ["./lib/core/network/"])["components"][0]
    assert folder["component"] == "lib/core/network" and len(folder["matched_files"]) == 4
    assert "lib/core/network/api_client.dart" not in folder["direct_importers"]
    missing, swift = cd.impact(graph, ["lib/nope.dart", "ios/Runner"])["components"]
    assert missing["note"] == "no scanned source file matches this path" and missing["counts"]["transitive_dependents"] == 0
    assert swift["note"].startswith("only unsupported files")


@pytest.fixture
def typescript(tmp_path):
    return tree(tmp_path / "web", {
        "tsconfig.json": '{\n  // comment\n  "$schema": "https://json.schemastore.org/tsconfig",\n  "compilerOptions": {\n'
                         '    "baseUrl": ".", /* block */\n    "paths": {"@/*": ["src/*"], "@utils": ["src/utils/format"],}\n  },\n}\n',
        "src/components/Button/index.tsx": "export * from './styles';\nexport { Button } from \"./Button\";\n",
        "src/components/Button/Button.tsx": "export const Button = () => null;\n",
        "src/components/Button/styles.ts": "export const s = 1;\n",
        "src/utils/format.ts": "export const format = (x) => x;\n",
        "src/utils/polyfill.js": "",
        "src/pages/CheckoutPage.tsx": "import { Button } from '../components/Button';\nimport { format } from '@/utils/format';\n"
                                      "import React from 'react';\n",
        "src/features/cart/CartView.tsx": "import Button from \"@/components/Button\";\n"
                                          "const f = require('../../utils/format');\n",
        "src/features/cart/cartViewModel.ts": "import {\n  Button,\n} from '../../components/Button';\nimport { f } from '@utils';\n",
        "src/esm.ts": "import { format } from './utils/format.js';\nimport x from 'src/components/Button';\n",
        "src/lazy.ts": "const page = await import('./pages/CheckoutPage');\n",
        "src/side.ts": "import './utils/polyfill';\nimport '../../outside';\n",
    })


def test_typescript_graph_aliases_and_screens(typescript):
    graph = cd.scan(typescript)
    imports = graph["imports"]
    assert imports["src/components/Button/index.tsx"] == ["src/components/Button/Button.tsx", "src/components/Button/styles.ts"]
    assert imports["src/pages/CheckoutPage.tsx"] == ["src/components/Button/index.tsx", "src/utils/format.ts"]
    assert imports["src/features/cart/CartView.tsx"] == ["src/components/Button/index.tsx", "src/utils/format.ts"]
    assert imports["src/features/cart/cartViewModel.ts"] == ["src/components/Button/index.tsx", "src/utils/format.ts"]
    assert imports["src/esm.ts"] == ["src/components/Button/index.tsx", "src/utils/format.ts"]
    assert imports["src/lazy.ts"] == ["src/pages/CheckoutPage.tsx"] and imports["src/side.ts"] == ["src/utils/polyfill.js"]
    assert cd.LIMITATIONS["typescript"] in graph["limitations"]
    result = cd.impact(graph, ["src/components/Button"])["components"][0]
    assert result["direct_importers"] == ["src/esm.ts", "src/features/cart/CartView.tsx",
                                          "src/features/cart/cartViewModel.ts", "src/pages/CheckoutPage.tsx"]
    assert "src/lazy.ts" in result["transitive_dependents"]
    assert result["screens"] == ["src/features/cart/CartView.tsx", "src/pages/CheckoutPage.tsx"]
    assert result["modules"] == ["cart", "src", "src/pages"]


def test_unparseable_tsconfig_is_a_limitation(tmp_path):
    repo = tree(tmp_path / "r", {"tsconfig.json": "{ not json", "a.ts": "import b from '@/b';\n", "jsconfig.json": "[]"})
    graph = cd.scan(repo)
    assert "tsconfig.json: could not be parsed; path aliases are not resolved" in graph["limitations"]
    assert graph["imports"] == {"a.ts": []}


def test_kotlin_and_java_graph(tmp_path):
    base = "app/src/main/java/com/example/shop/"
    repo = tree(tmp_path / "android", {
        base + "core/network/ApiClient.kt": "package com.example.shop.core.network\n\nclass ApiClient\n"
                                            "fun createClient() = ApiClient()\n",
        base + "core/network/Models.kt": "package com.example.shop.core.network\n\ndata class User(val id: String)\n"
                                         "internal sealed class Order\n",
        base + "feature/cart/CartScreen.kt": "package com.example.shop.feature.cart\n\n"
                                             "import com.example.shop.core.network.ApiClient // client\n"
                                             "import androidx.compose.runtime.Composable\n",
        base + "feature/cart/CartViewModel.kt": "package com.example.shop.feature.cart\n"
                                                "import com.example.shop.core.network.createClient as make\n",
        "app/src/main/kotlin/com/example/shop/feature/profile/ProfileScreen.kt":
            "package com.example.shop.feature.profile\nimport com.example.shop.core.network.*\n",
        base + "legacy/Legacy.java": "package com.example.shop.legacy;\n"
                                     "import static com.example.shop.core.network.ApiClient.Companion;\npublic final class Legacy {}\n",
        base + "feature/orders/OrdersScreen.kt": "package com.example.shop.feature.orders\n"
                                                 "import com.example.shop.core.network.Order\nimport com.other.pkg.Foo\n",
        base + "Mismatch.kt": "package com.other.pkg\n\nclass Foo\n",
        "app/src/test/java/NoPackage.java": "import com.example.shop.legacy.Legacy;\nclass NoPackage {}\n",
    })
    graph = cd.scan(repo)
    imports = graph["imports"]
    assert imports[base + "feature/cart/CartViewModel.kt"] == [base + "core/network/ApiClient.kt"]
    assert imports["app/src/main/kotlin/com/example/shop/feature/profile/ProfileScreen.kt"] == [
        base + "core/network/ApiClient.kt", base + "core/network/Models.kt"]
    assert imports[base + "feature/orders/OrdersScreen.kt"] == [base + "Mismatch.kt", base + "core/network/Models.kt"]
    assert imports["app/src/test/java/NoPackage.java"] == [base + "legacy/Legacy.java"]
    assert cd.LIMITATIONS["kotlin"] in graph["limitations"]
    result = cd.impact(graph, [base + "core/network/ApiClient.kt"])["components"][0]
    assert result["direct_importers"] == [
        base + "feature/cart/CartScreen.kt", base + "feature/cart/CartViewModel.kt", base + "legacy/Legacy.java",
        "app/src/main/kotlin/com/example/shop/feature/profile/ProfileScreen.kt"]
    assert result["modules"] == ["app/src", "cart", "legacy", "profile"]
    assert result["screens"] == [base + "feature/cart/CartScreen.kt",
                                 "app/src/main/kotlin/com/example/shop/feature/profile/ProfileScreen.kt"]


def test_python_package_graph(tmp_path):
    repo = tree(tmp_path / "py", {
        "src/shop/__init__.py": "",
        "src/shop/api/__init__.py": "from .client import Client\n",
        "src/shop/api/client.py": "import json\nimport requests\n",
        "src/shop/cart.py": "from __future__ import annotations\nfrom shop.api import client\nfrom . import utils\n",
        "src/shop/utils.py": "",
        "src/shop/views/checkout_view.py": "from ..cart import add\nfrom ..missing import x\n",
        "tests/test_cart.py": "import shop.cart as c, os\nfrom shop.api.client import (\n    Client,  # the client\n)\n"
                              "from shop.api import *\nimport shop.nothing.deep\n",
    })
    imports = cd.scan(repo)["imports"]
    assert imports["src/shop/api/__init__.py"] == ["src/shop/api/client.py"]
    assert imports["src/shop/cart.py"] == ["src/shop/api/client.py", "src/shop/utils.py"]
    assert imports["src/shop/views/checkout_view.py"] == ["src/shop/cart.py"]
    assert imports["tests/test_cart.py"] == ["src/shop/__init__.py", "src/shop/api/__init__.py", "src/shop/api/client.py",
                                             "src/shop/cart.py"]
    assert cd.dependents(cd.scan(repo), "src/shop/api/client.py") == [
        "src/shop/api/__init__.py", "src/shop/cart.py", "src/shop/views/checkout_view.py", "tests/test_cart.py"]


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
def test_git_listing_respects_gitignore(tmp_path):
    repo = tree(tmp_path / "g", {".gitignore": "ignored.py\n", "a.py": "import b\nimport ignored\n", "b.py": "",
                                 "ignored.py": "", "new.py": "import a\n", ".github/x.py": "import a\n"})
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "a.py", "b.py", ".gitignore", ".github/x.py"], check=True)
    graph = cd.scan(repo)
    assert graph["listing"] == "git ls-files"
    assert graph["files"] == ["a.py", "b.py", "new.py"] and graph["imports"]["a.py"] == ["b.py"]


def test_oversized_sources_and_git_failure(tmp_path, monkeypatch):
    repo = tree(tmp_path / "r", {"big.js": "x" * 50, "small.js": "require('./other')\n"})
    monkeypatch.setattr(cd, "MAX_SOURCE_BYTES", 10)

    def boom(*args, **kwargs):
        raise OSError("git missing")
    monkeypatch.setattr(cd.subprocess, "run", boom)
    graph = cd.scan(repo)
    assert graph["listing"] == "os.walk" and graph["unsupported"][0]["file"] == "big.js"
    assert cd.impact(graph, ["big.js"])["components"][0]["note"].startswith("only unsupported files")


def test_reverse_dependents_cycles_and_plain_mappings():
    graph = {"a": ["b"], "b": ["a"], "c": ["a"], "d": []}
    assert cd.reverse(graph) == {"a": ["b", "c"], "b": ["a"], "c": [], "d": []}
    assert cd.dependents(graph, "a") == ["b", "c"] and cd.dependents(graph, "a", transitive=False) == ["b", "c"]
    assert cd.dependents(graph, "b") == ["a", "c"] and cd.dependents(graph, "zzz") == []


def test_module_rules_and_screens():
    assert cd.module_of("lib/features/cart/data/x.dart") == "cart"
    assert cd.module_of("lib/modules/auth/a.dart") == "auth" and cd.module_of("lib/src/features/pay/a.dart") == "pay"
    assert cd.module_of("lib/screens/home_screen.dart") == "home_screen"
    assert cd.module_of("feature/search/src/main/java/a/B.kt") == "search"
    assert cd.module_of("src/screens/Login/index.tsx") == "Login"
    assert cd.module_of("main.py") == "." and cd.module_of("tools/a/b/c.py") == "tools/a"
    assert cd.module_of("x/y.dart", [r"^x/(y)"]) == "y"
    for rules, message in [("^a", "JSON list"), (["("], "invalid module rule"), (["^a"], "exactly one capture group")]:
        with pytest.raises(HarnessError, match=message):
            cd.module_of("a", rules)
    assert cd.is_screen("lib/pages/a.dart") and cd.is_screen("src/app/checkout/page.tsx")
    assert cd.is_screen("x/index.page.tsx") and cd.is_screen("x/HomeView.swift") and cd.is_screen("x/home-screen.ts")
    assert not cd.is_screen("x/cart_view_model.dart") and not cd.is_screen("x/CartViewModel.kt")
    assert not cd.is_screen("lib/features/review/reviewer.dart") and not cd.is_screen("x/preview.dart")
    assert not cd.is_screen("Makefile")


def test_cli(flutter, tmp_path, capsys):
    assert cd.main(["scan", "--repo", str(flutter)]) == 0
    assert json.loads(capsys.readouterr().out)["stats"]["files"] == 11
    out = tmp_path / "out" / "graph.json"
    assert cd.main(["scan", "--repo", str(flutter), "--out", str(out)]) == 0
    assert capsys.readouterr().out.strip() == str(out) and json.loads(out.read_text())["schema_version"] == 1
    component = "lib/core/network/api_client.dart"
    assert cd.main(["impact", "--graph", str(out), "--component", component, "--rules", '["^lib/features/([^/]+)/"]']) == 0
    assert json.loads(capsys.readouterr().out)["components"][0]["modules"] == ["cart", "home", "lib", "profile"]
    rules = tmp_path / "rules.json"
    rules.write_text('["^lib/(features)/"]')
    assert cd.main(["impact", "--repo", str(flutter), "--component", component, "--rules", str(rules)]) == 0
    assert json.loads(capsys.readouterr().out)["components"][0]["modules"] == ["features", "lib"]
    assert cd.main(["impact", "--repo", str(flutter), "--component", component]) == 0
    capsys.readouterr()
    for args, message in [(["impact", "--graph", str(tmp_path / "none.json"), "--component", "x"], "graph file not found"),
                          (["impact", "--repo", str(flutter), "--component", "x", "--rules", "[oops"], "--rules is neither a file"),
                          (["scan", "--repo", str(tmp_path / "missing")], "repository folder not found")]:
        assert cd.main(args) == 2
        assert f"Error: {message}" in capsys.readouterr().err


def test_cli_as_script(flutter):
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "code_deps.py"), "impact", "--repo", str(flutter),
                           "--component", "lib/core/network"], capture_output=True, text=True)
    assert proc.returncode == 0 and json.loads(proc.stdout)["components"][0]["counts"]["matched_files"] == 4
