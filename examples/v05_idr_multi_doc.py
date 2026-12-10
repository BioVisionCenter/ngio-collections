"""Collect the OME-Zarr v0.5 images of the IDR samples table into one collection.

The table (`IDR/ome-ngff-samples`) lists remote v0.5 images. Nothing is
downloaded but metadata: every image becomes a *local* multiscale `zarr.json`
whose `data[*].path` are `format: "http"` locators of the remote arrays (this
package's documented deviation: the revision makes only `relative` core), and
one `collection.json` references them all. A `bioformats2raw.layout` group
becomes a nested collection with one multiscale document per series. See
`v05_plate_convert.py` for how a v0.5 `multiscales` entry maps to the revision
layout.

    data/v05_idr_multi_doc/
    ├── collection.json        the collection of all the images
    ├── <image>.zarr/zarr.json one multiscale per plain image
    └── <image>/<n>.zarr/...   one multiscale per bioformats2raw series

Set NGC_OFFLINE=1 to skip (CI). Run with: pixi run --environment dev python examples/v05_idr_multi_doc.py
"""

import asyncio
import csv
import os
import urllib.parse
import urllib.request
from pathlib import Path

import ngio_collections as ngc

IDR_TABLE_URL = "https://raw.githubusercontent.com/IDR/ome-ngff-samples/refs/heads/main/_data/table.csv"
HTTP = ngc.HttpStore()


def read(url: str) -> dict:
    """The `ome` metadata of a remote v0.5 group (the store API is async)."""
    return asyncio.run(HTTP.get(url + "/zarr.json"))["attributes"]["ome"]


def image_name(zarr_url: str) -> str:
    """The last segment of `zarr_url` without `.zarr`, usable as an id."""
    name = urllib.parse.unquote(zarr_url).rsplit("/", 1)[-1].removesuffix(".zarr")
    return name.replace(" ", "_").replace("(", "").replace(")", "")


def _dataset_scale(dataset: dict) -> list[float]:
    return next(
        t["scale"] for t in dataset["coordinateTransformations"] if t["type"] == "scale"
    )


def build_multiscale(node_id: str, zarr_url: str, ome: dict) -> ngc.Node:
    """Translate one v0.5 `multiscales` entry into a multiscale node."""
    ms = ome["multiscales"][0]
    space = ngc.CoordinateSystem(
        id=f"{node_id}_space",
        axes=[
            ngc.Axis(name=a["name"], type=a.get("type"), unit=a.get("unit"))
            for a in ms["axes"]
        ],
    )
    full = _dataset_scale(ms["datasets"][0])
    arrays = []
    for level, dataset in enumerate(ms["datasets"]):
        factors = _dataset_scale(dataset)
        arrays.append(
            ngc.MultiscaleArray(
                name=dataset["path"],
                # an http locator of the remote array
                path=ngc.ZarrPath(format="http", href=f"{zarr_url}/{dataset['path']}"),
                downsamplingTransformations=(
                    [
                        ngc.ScaleDownsampling(
                            scale=[f / f0 for f, f0 in zip(factors, full)]
                        )
                    ]
                    if level
                    else None
                ),
            )
        )
    return ngc.new_multiscale(
        id=node_id,
        name=node_id,
        coordinate_systems=[space],
        coordinate_transformations=[
            ngc.ScaleTransformation(
                scale=full,
                input=node_id,
                output=space.id,
            )
        ],
        arrays=arrays,
    )


def write_image(node_id: str, zarr_url: str, write_path: Path, ome: dict) -> ngc.Node:
    """Write the multiscale document of one remote image; returns its entry."""
    print("image", node_id, "->", write_path)
    return ngc.create(
        str(write_path), build_multiscale(node_id, zarr_url, ome), overwrite=True
    )


def build_collection(base_path: Path) -> ngc.Node:
    """The in-memory tree, detached until `create` writes it."""
    with urllib.request.urlopen(IDR_TABLE_URL, timeout=30) as response:
        rows = list(csv.DictReader(response.read().decode("utf-8").splitlines()))

    collection = ngc.new_collection(id="idr_images", name="idr_images")
    v05_images = [r for r in rows if r["OME-NGFF version"] == "0.5" and not r["Wells"]]
    for index, row in enumerate(v05_images):
        # the table holds raw URLs (spaces, parentheses): percent-encode them
        zarr_url = urllib.parse.quote(row["File Path"].rstrip("/"), safe=":/")
        name = image_name(zarr_url)
        ome = read(zarr_url)

        if "bioformats2raw.layout" not in ome:
            entry = write_image(name, zarr_url, base_path / f"{name}.zarr", ome)
            collection = collection.add_external(entry)
            continue

        # One multiscale document per series, until the next series is missing.
        entries = []
        while True:
            series = len(entries)
            try:
                series_ome = read(f"{zarr_url}/{series}")
            except FileNotFoundError:
                break
            entries.append(
                write_image(
                    f"{name}_{series}",
                    f"{zarr_url}/{series}",
                    base_path / name / f"{series}.zarr",
                    series_ome,
                )
            )
        collection = collection.add(
            ngc.new_collection(
                id=f"{index}_bf2raw", name=f"{index}_bf2raw"
            ).add_external(*entries)
        )

    return collection


def main() -> None:
    if os.environ.get("NGC_OFFLINE"):
        print("NGC_OFFLINE set: skipping the IDR samples conversion")
        return
    base_path = Path(__file__).parent / "data" / Path(__file__).stem
    url = str(base_path / "collection.json")
    ngc.create(url, build_collection(base_path), overwrite=True)

    view = ngc.open_resolved(url)
    print(f"wrote {url}")
    print("images:", sum(1 for n in view.walk() if n.type == "multiscale"))
    print("validation:", view.validate(ngc.ALL_VALIDATORS))


if __name__ == "__main__":
    main()
