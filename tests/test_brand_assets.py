"""Keep the shipped icon and theme lockups in sync, without image dependencies."""
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

from firmhand import server

ROOT = Path(__file__).resolve().parents[1]
NS = "{http://www.w3.org/2000/svg}"
PALETTE = ("#FFC42E", "#FF8A2A", "#22C3F3", "#3A78FF", "#FF8A2A",
           "#FF4A4A", "#FF4D8D", "#7A4DFF", "#3A78FF")


def svg(name):
    return ET.parse(ROOT / name).getroot()


def colors(root):
    return tuple(g.find(NS + "stop").get("stop-color") for g in root.iter(NS + "radialGradient"))


def test_signature_and_original_spectrum_match_in_both_themes_and_readme():
    paths = []
    for theme in ("light", "dark"):
        logo = svg(f"src/firmhand/web/logo-on-{theme}.svg")
        header = svg(f"docs/assets/readme-header-{theme}.svg")
        assert colors(logo) == colors(header) == PALETTE
        logo_paths = list(logo.iter(NS + "path"))
        header_paths = list(header.iter(NS + "path"))
        mark = logo_paths[0].get("d")
        assert all(p.get("d") == mark for p in logo_paths[:10] + header_paths[:10])
        assert len(logo_paths) == 11 and len(header_paths) == 12
        assert logo_paths[10].get("d") == header_paths[10].get("d")
        for wordmark in (logo_paths[10], header_paths[10]):
            assert wordmark.get("stroke") == wordmark.get("fill")
            assert wordmark.get("stroke-width") == "4"
            assert wordmark.get("stroke-linejoin") == "round"
        paths.append((mark, logo_paths[10].get("d"), logo.get("viewBox")))
    assert paths[0] == paths[1]
    icon = svg("src/firmhand/web/favicon.svg")
    assert colors(icon) == PALETTE
    assert icon.find(NS + "path").get("fill") == "#FFFFFF"
    assert all(rect.get("rx") == "115.2" for rect in icon.findall(NS + "rect"))


def test_web_serves_the_same_brand_assets_that_ship_on_disk():
    for name in ("favicon.svg", "logo-on-light.svg", "logo-on-dark.svg"):
        data, content_type = server.STATIC["/" + name]
        assert content_type == "image/svg+xml"
        assert data == (ROOT / "src/firmhand/web" / name).read_bytes()


def test_readme_identifies_the_fork_without_claiming_upstream_benchmarks():
    readme = (ROOT / "README.md").read_text()
    assert readme.startswith("# Firmhand\n")
    assert "https://github.com/mlld-lang/mlld" in readme
    assert "https://github.com/microsoft/FreeHand" in readme
    assert "docs/assets/readme-header-benchmarks.png" not in readme
    license_text = (ROOT / "LICENSE").read_text()
    assert "Copyright (c) Microsoft Corporation." in license_text
    assert "Firmhand contributors" in license_text
