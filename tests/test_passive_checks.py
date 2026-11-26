import json
import subprocess
import sys

import pytest

from conftest import REPO
from scripts import passive_checks as pc
from scripts.common import HarnessError


def write(path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding=encoding)
    return path


@pytest.fixture
def app(tmp_path):
    """A synthetic multi-platform app repository with deliberate localization defects."""
    repo = tmp_path / "app"
    # Flutter ARB with an l10n.yaml template that is not English.
    write(repo / "l10n.yaml", "arb-dir: lib/l10n\ntemplate-arb-file: app_pl.arb  # base\n")
    write(repo / "lib/l10n/app_pl.arb", json.dumps({
        "@@locale": "pl", "title": "Koszyk", "@title": {"description": "x"},
        "items": "{count, plural, one{{count} produkt} few{{count} produkty} other{{count} produktów}}",
        "greeting": "Cześć {name}", "brand": "ShopKit Pro", "ok": "OK", "only_pl": "Tylko",
    }))
    write(repo / "lib/l10n/app_en.arb", json.dumps({
        "title": "Cart", "items": "{count, plural, one{{count} item} other{{count} items}}",
        "greeting": "Hello {userName}", "brand": "ShopKit Pro", "ok": "OK", "extra": "Extra", "blank": " ",
    }))
    write(repo / "lib/l10n/intl_messages.arb", "{}")
    # Generated or vendored folders are skipped.
    write(repo / "build/app_de.arb", "{}")
    write(repo / ".dart_tool/x/app_de.arb", "{}")
    write(repo / "node_modules/pkg/locales/de.json", "{}")
    # iOS .strings (UTF-16 with BOM for one language) and a string catalog.
    write(repo / "ios/Runner/en.lproj/Localizable.strings",
          '/* Cart */\n"cart.title" = "Cart";\n// comment\n"cart.count" = "%d items in %@";\n'
          'bare_key = "Line one\\nline \\"two\\"\n continues";\n"unicode" = "\\U00e9t\\u00e9";\n')
    write(repo / "ios/Runner/pl.lproj/Localizable.strings",
          '"cart.title" = "Koszyk";\n"cart.count" = "%@ produktów";\n"bare_key" = "";\n', encoding="utf-16")
    write(repo / "ios/Runner/Base.lproj/Main.strings", '"a" = "b";\n')
    write(repo / "ios/Runner/Localizable.xcstrings", json.dumps({
        "sourceLanguage": "en", "version": "1.0",
        "strings": {
            "Welcome back": {"localizations": {"de": {"stringUnit": {"state": "translated", "value": "Willkommen zurück"}}}},
            "%lld points": {"localizations": {
                "en": {"variations": {"plural": {"one": {"stringUnit": {"value": "%lld point"}},
                                                 "other": {"stringUnit": {"value": "%lld points"}}}}},
                "de": {"variations": {"plural": {"other": {"stringUnit": {"value": "%d Punkte"}}}}}}},
            "Device": {"localizations": {"en": {"variations": {"device": {"iphone": {"stringUnit": {"value": "Phone"}}}}}}},
            "Old": {"extractionState": "stale"},
            "Logo": {"shouldTranslate": False},
        }}))
    # Android with plurals, string-array, CDATA, translatable=false and qualifiers.
    write(repo / "android/app/src/main/res/values/strings.xml", """<?xml version="1.0" encoding="utf-8"?>
<resources xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2">
  <string name="app_name" translatable="false">ShopKit</string>
  <string name="welcome">Welcome, <xliff:g id="name">%1$s</xliff:g>!</string>
  <string name="quoted">"Don\\'t stop"</string>
  <string name="html"><![CDATA[<b>Bold</b> text]]></string>
  <plurals name="items"><item quantity="one">%d item</item><item quantity="other">%d items</item></plurals>
  <string-array name="sizes"><item>Small</item><item>Large</item></string-array>
  <string name="settings_title">Settings</string>
</resources>""")
    write(repo / "android/app/src/main/res/values-pl/strings.xml", """<resources>
  <string name="welcome">Witaj, %2$s!</string>
  <string name="quoted">Nie przestawaj</string>
  <string name="html"><![CDATA[<b>Pogrubione</b>]]></string>
  <plurals name="items"><item quantity="one">%d produkt</item><item quantity="few">%d produkty</item>
    <item quantity="many">%d produktów</item><item quantity="other">%d produktu</item></plurals>
  <string-array name="sizes"><item>Mały</item><item>Duży</item></string-array>
  <string name="settings_title">Settings</string>
</resources>""")
    write(repo / "android/app/src/main/res/values-ja/strings.xml", """<resources>
  <plurals name="items"><item quantity="other">%d 件</item></plurals>
</resources>""")
    write(repo / "android/app/src/main/res/values-night/strings.xml", "<resources/>")
    write(repo / "android/app/src/main/res/values-pt-rBR/strings.xml", "<resources><string name='welcome'>Olá, %1$s!</string></resources>")
    write(repo / "android/app/src/main/res/values-b+sr+Latn/strings.xml", "<resources><broken>")
    # Generic JSON i18n: flat files and an i18next folder layout.
    write(repo / "web/src/i18n/en.json", json.dumps({"nav": {"home": "Home", "cart": "Cart {{count}}"},
                                                     "list": ["a", None, 3], "msg_one": "One", "msg_other": "{n} msgs"}))
    write(repo / "web/src/i18n/de.json", json.dumps({"nav": {"home": "Startseite", "cart": "Warenkorb {count}"},
                                                     "list": ["a", "b", 3], "msg_other": "{n} Nachrichten"}))
    write(repo / "web/src/i18n/settings.json", "{}")
    write(repo / "web/public/locales/en/common.json", json.dumps({"save": "Save %s"}))
    write(repo / "web/public/locales/fr/common.json", "[1, 2]")
    return repo


def by(result, check=None, language=None, key=None):
    return [f for f in result["findings"] if (check is None or f["check"] == check)
            and (language is None or f["language"] == language) and (key is None or f["key"] == key)]


def test_find_localization_files(app):
    files = {f["file"]: f for f in pc.find_localization_files(app)}
    assert "build/app_de.arb" not in files and ".dart_tool/x/app_de.arb" not in files
    assert not any(f.startswith("node_modules") for f in files)
    assert files["lib/l10n/app_pl.arb"]["language"] == "pl" and files["lib/l10n/app_en.arb"]["language"] == "en"
    assert files["lib/l10n/app_en.arb"]["catalog"] == "lib/l10n/*.arb"
    assert files["lib/l10n/intl_messages.arb"]["language"] is None
    assert files["ios/Runner/pl.lproj/Localizable.strings"]["catalog"] == "ios/Runner/*.lproj/Localizable.strings"
    assert files["ios/Runner/Localizable.xcstrings"]["format"] == "xcstrings"
    android = "android/app/src/main/res/"
    assert files[android + "values/strings.xml"]["language"] == "default"
    assert files[android + "values-pt-rBR/strings.xml"]["language"] == "pt-BR"
    assert files[android + "values-b+sr+Latn/strings.xml"]["language"] == "sr-Latn"
    assert files[android + "values-night/strings.xml"]["language"] is None
    assert files["web/public/locales/fr/common.json"]["catalog"] == "web/public/locales/*/common.json"
    assert files["web/src/i18n/settings.json"]["format"] is None
    only_arb = pc.find_localization_files(app, ["**/*.arb"])
    assert {f["format"] for f in only_arb} == {"arb"}


def test_run_localization_findings(app):
    result = pc.run_localization(app)
    catalogs = {c["catalog"]: c for c in result["catalogs"]}
    assert catalogs["lib/l10n/*.arb"]["base_language"] == "pl"  # l10n.yaml template wins over "en"
    assert catalogs["ios/Runner/*.lproj/Localizable.strings"]["base_language"] == "en"
    assert catalogs["ios/Runner/*.lproj/Main.strings"]["base_language"] == "Base"
    assert catalogs["ios/Runner/Localizable.xcstrings"]["languages"] == ["de", "en"]
    assert catalogs["android/app/src/main/res/values*/strings.xml"]["base_language"] == "default"
    # ARB: ICU plural bodies compare by top-level argument only; renamed placeholder is a mismatch.
    assert by(result, "placeholder_mismatch", "en", "greeting")[0]["detail"] == \
        "placeholders differ: pl ['{name}'] vs en ['{userName}']"
    assert not by(result, "placeholder_mismatch", "en", "items")
    assert by(result, "missing_key", "en", "only_pl")[0]["severity"] == "high"
    assert by(result, "extra_key", "en", "extra")[0]["severity"] == "info"
    assert by(result, "empty_value", "en", "blank")[0]["severity"] == "medium"
    assert by(result, "identical_to_base", "en", "brand") and not by(result, "identical_to_base", "en", "ok")
    # iOS .strings: printf multiset, escapes, multi-line value, UTF-16 file.
    ios = "ios/Runner/pl.lproj/Localizable.strings"
    mismatch = by(result, "placeholder_mismatch", "pl", "cart.count")[0]
    assert mismatch["file"] == ios and mismatch["evidence"] == "en: %d items in %@ | pl: %@ produktów"
    assert by(result, "empty_value", "pl", "bare_key") and by(result, "missing_key", "pl", "unicode")
    # xcstrings: source language defaults to the key; stale and untranslatable keys skipped; plural groups.
    xc = {(f["check"], f["language"], f["key"]) for f in by(result) if f["file"].endswith(".xcstrings")}
    assert ("missing_key", "de", "Device[device=iphone]") in xc
    assert ("placeholder_mismatch", "de", "%lld points[*]") in xc
    assert not any(key in ("Old", "Logo") for _, _, key in xc)
    # Android: positional placeholders, plural categories per language, CDATA, quotes, qualifiers.
    pl = "android/app/src/main/res/values-pl/strings.xml"
    assert by(result, "placeholder_mismatch", "pl", "welcome")[0]["file"] == pl
    assert not by(result, "missing_key", "ja", "items[*]") and not by(result, "placeholder_mismatch", "pl", "items[*]")
    assert by(result, "missing_key", "ja", "welcome") and not by(result, key="app_name")
    assert by(result, "identical_to_base", "pl", "settings_title")
    assert not by(result, "placeholder_mismatch", "pt-BR")
    # JSON: mustache vs ICU braces differ; nested keys flattened; i18next plural suffix grouping.
    assert by(result, "placeholder_mismatch", "de", "nav.cart")[0]["detail"] == \
        "placeholders differ: en ['{{count}}'] vs de ['{count}']"
    assert by(result, "empty_value", "en", "list.1") and not by(result, "missing_key", "de", "msg_*")
    notes = "\n".join(result["notes"])
    assert "intl_messages.arb: language not recognised" in notes and "values-night/strings.xml: language not" in notes
    assert "values-b+sr+Latn/strings.xml: could not parse" in notes and "fr/common.json: could not parse" in notes
    assert "settings.json: not a recognised localization format" in notes
    assert result["counts"]["findings"] == len(result["findings"]) and result["counts"]["suppressed"] == 0
    keys = [(pc.SEVERITY_ORDER[f["severity"]], f["check"], f["file"], f["language"], f["key"]) for f in result["findings"]]
    assert keys == sorted(keys)
    assert all(len(f["fingerprint"]) == 16 for f in result["findings"])
    assert str(app) not in json.dumps(result)


def test_config_and_rejected_findings(app, tmp_path):
    config = {"localization": {"globs": ["**/*.arb", "**/*.lproj/*.strings"], "base_language": "en",
                               "ignore_keys": ["^bra"], "ignore_checks": ["identical_to_base"]}}
    first = pc.run_localization(app, config)
    target = by(first, "extra_key", "pl", "only_pl")[0]
    rejected = write(tmp_path / "docs/rejected-findings.jsonl",
                     json.dumps({"fingerprint": target["fingerprint"], "reason": "intentional"}) + "\n\n[1]\n")
    result = pc.run_localization(app, config, rejected)
    assert result["counts"]["suppressed"] == 1 and not by(result, key="only_pl")
    assert {c["catalog"] for c in result["catalogs"]} == {"lib/l10n/*.arb", "ios/Runner/*.lproj/Localizable.strings",
                                                          "ios/Runner/*.lproj/Main.strings"}
    arb = [c for c in result["catalogs"] if c["catalog"] == "lib/l10n/*.arb"][0]
    assert arb["base_language"] == "en" and by(result, "missing_key", "pl", "extra")
    assert not by(result, "identical_to_base") and not by(result, key="brand")
    assert pc.load_rejected(None) == set() and pc.load_rejected(tmp_path / "nope.jsonl") == set()
    write(tmp_path / "bad.jsonl", '{"fingerprint": "x"}\nnot json\n')
    with pytest.raises(HarnessError, match="bad.jsonl line 2: invalid JSON"):
        pc.run_localization(app, None, tmp_path / "bad.jsonl")


@pytest.mark.parametrize("config, message", [
    ([], "must be an object"),
    ({"localization": []}, "`localization` must be an object"),
    ({"localization": {"globs": "**/*.arb"}}, "list of glob strings"),
    ({"localization": {"base_language": 1}}, "must be a string"),
    ({"localization": {"ignore_keys": ["("]}}, "invalid ignore_keys regex"),
    ({"localization": {"ignore_checks": ["nope"]}}, "unknown checks in ignore_checks: nope"),
])
def test_config_errors(app, config, message):
    with pytest.raises(HarnessError, match=message):
        pc.run_localization(app, config)


def test_parsers_and_placeholders():
    assert pc.parse_strings('"a" = "x";\n') == {"a": "x"}
    for text, message in [('"a" = "x"', "expected ';'"), ('"a" "x";', "expected '='"), ('/* open', "unterminated comment"),
                          ('"a" = "x', "unterminated string"), ('"a" = @;', "unexpected character '@'")]:
        with pytest.raises(ValueError, match=message):
            pc.parse_strings(text)
    assert pc.parse_strings('// only a comment') == {}
    assert pc.icu_arguments("{a} and {b, select, x{{c}} other{d}} {") == ["a", "b"]
    assert pc.placeholders("%1$s of %2$d (100%%) %.2f %lld %#@n@", "android") == ["%#@n@", "%.2f", "%1$s", "%2$d", "%lld"]
    assert pc.placeholders("50% off", "strings") == []
    assert pc.placeholders("{{a}} {b} %s", "json") == ["%s", "{b}", "{{a}}"]
    assert pc.flatten({"a": {"b": [True, {"c": "d"}]}}) == {"a.b.0": "true", "a.b.1.c": "d"}
    with pytest.raises(ValueError):
        pc.parse_arb("[]")
    with pytest.raises(ValueError):
        pc.parse_xcstrings("[]")
    assert pc.parse_arb('{"a": 1, "@a": {}}') == {"a": "1"}
    assert pc.android_language("values-") is None and pc.android_language("values-pl-night") is None
    assert pc.android_language("values-b+zz") is None and pc.android_language("values-v21") is None
    assert pc.is_language("zh_Hant") and not pc.is_language("web")


def test_duplicate_language_and_fallback_base(tmp_path):
    repo = tmp_path / "r"
    write(repo / "i18n/de.json", json.dumps({"a": "Eins"}))
    write(repo / "i18n/fr.json", json.dumps({"a": "Un", "b": "Deux"}))
    write(repo / "lib/l10n/app_en.arb", json.dumps({"a": "A"}))
    write(repo / "lib/l10n/other_en.arb", json.dumps({"a": "B"}))
    result = pc.run_localization(repo)
    catalogs = {c["catalog"]: c for c in result["catalogs"]}
    assert catalogs["i18n/*.json"]["base_language"] == "de"  # no configured base, no "en": first language
    assert by(result, "extra_key", "fr", "b")
    assert any("other_en.arb: a second file for language en" in n for n in result["notes"])


def test_render_markdown(app):
    result = pc.run_localization(app)
    text = pc.render_markdown(result)
    assert text.startswith("# Passive findings\n")
    assert "hypothesis" in text and "| Check | Severity | File | Language | Key | Detail |" in text
    assert "| missing_key | high | `lib/l10n/app_en.arb` | en | `only_pl` |" in text
    assert "## Notes" in text
    empty = pc.render_markdown({"counts": {"catalogs": 0, "files": 0, "findings": 0, "by_severity": {}, "suppressed": 0},
                                "findings": [], "notes": []})
    assert "No findings." in empty and "(none)" in empty and "## Notes" not in empty


def test_cli(app, tmp_path, capsys, monkeypatch):
    config = write(tmp_path / "passive-checks.json", json.dumps({"localization": {"globs": ["**/*.arb"]}}))
    assert pc.main(["localization", "--repo", str(app), "--config", str(config), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["check"] == "localization" and data["counts"]["catalogs"] == 1
    out = tmp_path / "reports" / "passive.md"
    assert pc.main(["localization", "--repo", str(app), "--out", str(out)]) == 0
    assert capsys.readouterr().out.strip() == str(out) and out.read_text().startswith("# Passive findings")
    monkeypatch.chdir(tmp_path)
    assert pc.main(["localization", "--repo", str(app)]) == 0
    assert capsys.readouterr().out.strip() == "passive-findings.md" and (tmp_path / "passive-findings.md").is_file()
    assert pc.main(["localization", "--repo", str(tmp_path / "missing")]) == 2
    assert "Error: repository folder not found" in capsys.readouterr().err
    assert pc.main(["localization", "--repo", str(app), "--config", str(tmp_path / "nope.json")]) == 2
    assert "Error: config file not found" in capsys.readouterr().err


def test_cli_as_script(app):
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "passive_checks.py"), "localization", "--repo", str(app),
                           "--json"], capture_output=True, text=True)
    assert proc.returncode == 0 and json.loads(proc.stdout)["counts"]["findings"] > 0


def test_slang_i18n_json_files_are_recognised(tmp_path):
    repo = tmp_path / "app"
    (repo / "lib/i18n").mkdir(parents=True)
    (repo / "lib/i18n/en.i18n.json").write_text(json.dumps({"home": {"title": "Hi {name}", "empty": ""}}))
    (repo / "lib/i18n/de_DE.i18n.json").write_text(json.dumps({"home": {"title": "Hallo"}}))
    found = {f["file"]: f for f in pc.find_localization_files(repo)}
    assert found["lib/i18n/en.i18n.json"]["language"] == "en" and found["lib/i18n/de_DE.i18n.json"]["language"] == "de_DE"
    checks = {(f["check"], f["language"], f["key"]) for f in pc.run_localization(repo)["findings"]}
    assert ("empty_value", "en", "home.empty") in checks and ("placeholder_mismatch", "de_DE", "home.title") in checks
