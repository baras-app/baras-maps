#!/usr/bin/env python3
"""Extract the replay maps of every operation and PvP zone from the SWTOR client.

For each `[area]` in the encounter definitions given by --encounters, and each
area listed by --areas, this finds the game area with the same id, reads its map pages from the game's object
database and writes, in this repository:

  maps/<area>__<page>.webp   the page image
  pages.toml                 every page with the world area it covers and its image's SHA-256

Run through `just extract-maps` in the BARAS repository: it needs the ability extractor's modules and
venv (zstandard) and ImageMagick's `magick`.

What the game stores, checked against real fights (2026-11):
- `mapAreasData` lists every game area with the id the combat log writes in
  AreaEntered (`mapAreasDataDisplayNameId`).
- `world.areas.<game area>.mapdata` lists the area's pages: a name and a min
  and max corner as (x, height, y) in decametres. The log is in metres with
  height last, so bounds are corner * 10 with the last two axes swapped.
- `<page>_r.dds` covers exactly that square: min x at the left edge, min y at
  the top. The "mini" corners describe the minimap tile grid, not this image.
- A page's height range is only written out when another page is stacked above
  or below it; otherwise the page covers its footprint at any height.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent

FIELD_AREAS = "4611686052789731195"  # mapAreasDataObjectList
FIELD_LOG_AREA_ID = "4611686052789731199"  # mapAreasDataDisplayNameId
FIELD_PAGE_NAME = "4611686020073980011"  # mapName
FIELD_PAGE_MIN = "4611686020073980015"  # mapPageMinCoord
FIELD_PAGE_MAX = "4611686020073980016"  # mapPageMaxCoord

DECAMETRE = 10.0
# Players jump, get knocked up and stand on props: a page's height range is widened by this
HEIGHT_MARGIN = 5.0
WEBP_QUALITY = "85"
# Two pages are floors of one place when they share this much of the smaller footprint
STACKED_OVERLAP = 0.25
# A page this many times wider than another is the instance overview, not a floor
WIDER_PAGE = 3.0


def definition_areas(encounters: Path) -> dict[int, str]:
    """Log area id → definition file stem, for every definition in the folder."""
    areas = {}
    for path in sorted(encounters.glob("*.toml")):
        if path.stem.endswith("_custom"):
            continue
        area = tomllib.loads(path.read_text(encoding="utf-8")).get("area", {})
        area_id = area.get("id", area.get("area_id"))
        if area_id:
            areas[int(area_id)] = path.stem
    return areas


def listed_areas(csv_path: Path) -> dict[int, str]:
    """Log area id → slug, from a CSV with `id` and `slug` columns (BARAS's pvp_areas.csv)."""
    with csv_path.open(encoding="utf-8", newline="") as file:
        return {int(row["id"]): row["slug"] for row in csv.DictReader(file)}


def page_label(page: str) -> str:
    return (re.sub(r"^map_?", "", page).replace("_", " ").strip() or page).title()


def is_stacked(page: dict, others: list[dict]) -> bool:
    """Whether another page of a similar scale sits above or below this one.

    Only then does height decide which page a position is on. Everywhere else a
    page covers its footprint at any height: fights drop through floors (Soa),
    and players get thrown well outside the height the page was drawn for.
    """
    width, depth = page["max_x"] - page["min_x"], page["max_y"] - page["min_y"]
    for other in others:
        if other is page or (other["max_x"] - other["min_x"]) > width * WIDER_PAGE:
            continue
        shared_x = min(page["max_x"], other["max_x"]) - max(page["min_x"], other["min_x"])
        shared_y = min(page["max_y"], other["max_y"]) - max(page["min_y"], other["min_y"])
        if shared_x <= 0 or shared_y <= 0 or shared_x * shared_y < width * depth * STACKED_OVERLAP:
            continue
        if other["max_z"] < page["min_z"] or other["min_z"] > page["max_z"]:
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=Path, required=True, help="SWTOR Assets folder (.tor archives)")
    parser.add_argument("--extractor", type=Path, required=True, help="Ability extractor checkout")
    parser.add_argument("--encounters", type=Path, required=True, help="Folder of encounter TOMLs to take areas from")
    parser.add_argument("--areas", type=Path, help="CSV (id, slug columns) of further areas, e.g. PvP zones")
    parser.add_argument("--out", type=Path, default=REPO)
    args = parser.parse_args()

    sys.path.insert(0, str(args.extractor))
    from extractor.extract import extract_relevant_files
    from extractor.gom.gom import GomLookup, parse_gom_js
    from extractor.graph import BucketStore
    from extractor.hashlist import load_hash_dictionary_bin
    from extractor.myp_archive import discover_archives, iter_archive_files
    from extractor.node import fields_to_dict

    wanted = definition_areas(args.encounters)
    if args.areas:
        wanted |= listed_areas(args.areas)
    data_dir = args.extractor / "data"
    (args.out / "maps").mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="baras-maps-") as work:
        work = Path(work)
        print("Reading the game's object database…")
        resources = extract_relevant_files(args.assets, work, data_dir)
        gom = GomLookup.from_resources(resources, names=parse_gom_js(data_dir / "gom.js"))
        store = BucketStore(resources)
        store.build_index(gom)

        def fields(node_id: str) -> list[dict]:
            return fields_to_dict(store.parse_node(node_id, gom).fields)

        # ─── Game area for each wanted area ──────────────────────────────────
        areas_node = next(e for e in store.index.values() if e.base_class_name == "mapAreasData")
        area_list = next(f for f in fields(areas_node.node_id) if f["id"] == FIELD_AREAS)
        # One log id can name several game areas (phases of one place): all are read
        game_areas: dict[int, list[str]] = {}
        for entry in area_list["value"]["list"]:
            by_id = {f["id"]: f["value"] for f in entry["value"]}
            log_id = int(by_id.get(FIELD_LOG_AREA_ID, 0))
            if log_id in wanted and f"world.areas.{entry['key']}.mapdata" in store.fqn_to_id:
                game_areas.setdefault(log_id, []).append(str(entry["key"]))
        for log_id, name in wanted.items():
            if log_id not in game_areas:
                print(f"  ! {name}: no game area with map data for id {log_id}")

        # ─── Pages ──────────────────────────────────────────────────────────
        pages = {}  # lowercase archive path → (log area id, page name, bounds)
        for log_id, area in ((i, a) for i, areas in game_areas.items() for a in areas):
            node = store.fqn_to_id[f"world.areas.{area}.mapdata"]
            for page in fields(node)[0]["value"]["list"]:
                by_id = {f["id"]: f["value"] for f in page}
                name, lo, hi = by_id.get(FIELD_PAGE_NAME), by_id.get(FIELD_PAGE_MIN), by_id.get(FIELD_PAGE_MAX)
                if not name or not lo or not hi or lo[0] >= hi[0] or lo[2] >= hi[2]:
                    continue
                bounds = {
                    "min_x": lo[0] * DECAMETRE,
                    "max_x": hi[0] * DECAMETRE,
                    "min_y": lo[2] * DECAMETRE,
                    "max_y": hi[2] * DECAMETRE,
                    "min_z": lo[1] * DECAMETRE - HEIGHT_MARGIN,
                    "max_z": hi[1] * DECAMETRE + HEIGHT_MARGIN,
                }
                pages[f"/resources/world/areas/{area}/{name}_r.dds".lower()] = (log_id, name, bounds)

        # ─── Images ─────────────────────────────────────────────────────────
        print(f"Extracting {len(pages)} page images…")
        hashes = load_hash_dictionary_bin(data_dir / "hashes.bin")
        written = {}  # log area id → [(page name, image file, bounds)]
        for archive in discover_archives(args.assets):
            for path, data in iter_archive_files(archive, hashes, path_filter=lambda p: p.lower() in pages):
                log_id, name, bounds = pages[path.lower()]
                image = f"{wanted[log_id]}__{name}.webp"
                dds = work / "page.dds"
                dds.write_bytes(data)
                subprocess.run(["magick", str(dds), "-quality", WEBP_QUALITY, str(args.out / "maps" / image)], check=True)
                written.setdefault(log_id, []).append((name, image, bounds))

    # ─── Index ──────────────────────────────────────────────────────────────
    lines = [
        "# Generated by extract_maps.py (`just extract-maps`). Do not edit.",
        "# Map pages of each area, smallest first: an entity is on the first page that contains it.",
    ]
    stacked_pages = 0
    for log_id in sorted(written, key=lambda i: wanted[i]):
        # Room pages come before the pages that span the whole instance
        ordered = sorted(
            {name: (name, image, b) for name, image, b in written[log_id]}.values(),
            key=lambda p: (p[2]["max_x"] - p[2]["min_x"]) * (p[2]["max_y"] - p[2]["min_y"]),
        )
        lines += ["", "[[area]]", f"id = {log_id}", f'name = "{wanted[log_id]}"']
        all_bounds = [b for _, _, b in ordered]
        for name, image, bounds in ordered:
            sha256 = hashlib.sha256((args.out / "maps" / image).read_bytes()).hexdigest()
            lines += ["", "[[area.maps]]", f'image = "{image}"', f'label = "{page_label(name)}"', f'sha256 = "{sha256}"']
            stacked = is_stacked(bounds, all_bounds)
            stacked_pages += stacked
            lines += [f"{key} = {value:.2f}" for key, value in bounds.items() if stacked or not key.endswith("_z")]
        print(f"  {wanted[log_id]}: {len(ordered)} pages")
    (args.out / "pages.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    missing = len(pages) - sum(len(v) for v in written.values())
    total = sum(len(v) for v in written.values())
    print(f"✓ {args.out}: {total} pages ({stacked_pages} limited by height), {missing} without an image")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
