"""The Superset dashboard bundle (helm/.../files/csr-dashboards.zip) against the reporting view.

Every chart's grouping, metrics and filter run as SQL on the view it reads, so a
chart that names a column the view lacks, or a metric Postgres refuses, fails
here rather than as an empty tile in Superset; and the bundle's dataset must list
the view's current columns (rebuild it with scripts/build_dashboards.py when the
view changes).
"""

import io
import zipfile
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

pytestmark = pytest.mark.asyncio(loop_scope="session")

BUNDLE = Path(__file__).resolve().parents[2] / "helm/openg2p-crop-sown-registry/files/csr-dashboards.zip"


def _bundle() -> dict:
    with zipfile.ZipFile(io.BytesIO(BUNDLE.read_bytes())) as z:
        return {name: yaml.safe_load(z.read(name)) for name in z.namelist()}


def _parts(kind: str, files: dict) -> list:
    return [doc for name, doc in files.items() if f"/{kind}/" in name]


async def test_the_dataset_is_the_view_as_it_is(database):
    files = _bundle()
    datasets = _parts("datasets", files)
    assert {d["table_name"] for d in datasets} == {"csr_rpt_crop_season"}
    async with database.connect() as conn:
        for dataset in datasets:
            columns = list((await conn.execute(text(
                "SELECT a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                "WHERE c.relname = :v AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"),
                {"v": dataset["table_name"]})).scalars())
            assert [c["column_name"] for c in dataset["columns"]] == columns, (
                f"{dataset['table_name']} changed: rebuild the bundle (scripts/build_dashboards.py)")


async def test_every_chart_runs_on_its_view(database):
    files = _bundle()
    datasets = {d["uuid"]: d for d in _parts("datasets", files)}
    charts = _parts("charts", files)
    assert len(charts) == 18
    async with database.connect() as conn:
        for chart in charts:
            params = chart["params"]
            dataset = datasets[chart["dataset_uuid"]]
            columns = {c["column_name"] for c in dataset["columns"]}
            dims = ([params["x_axis"]] if params.get("x_axis") else []) + list(params.get("groupby") or [])
            assert set(dims) <= columns, (chart["slice_name"], dims)
            exprs = [f"date_trunc('month', \"{d}\")" if d == params.get("x_axis") and params.get("time_grain_sqla")
                     else f'"{d}"' for d in dims]
            metrics = params.get("metrics") or [params["metric"]]
            filters = [f["sqlExpression"] for f in params.get("adhoc_filters") or []]
            assert filters == ["replaced_by_crop_season_id IS NULL"], chart["slice_name"]
            sql = f'SELECT {", ".join(exprs + [m["sqlExpression"] for m in metrics])} FROM {dataset["table_name"]}'
            sql += " WHERE " + " AND ".join(filters)
            if dims:
                sql += " GROUP BY " + ", ".join(exprs)
            await conn.execute(text(sql))  # raises on a bad column or metric


async def test_every_dashboard_places_its_charts(database):
    files = _bundle()
    charts = {c["uuid"] for c in _parts("charts", files)}
    dashboards = _parts("dashboards", files)
    assert {d["dashboard_title"] for d in dashboards} == {
        "Crop Area, Production and Yield", "Season Progress and Crop Health"}
    placed = set()
    for dashboard in dashboards:
        tiles = [v["meta"]["uuid"] for v in dashboard["position"].values()
                 if isinstance(v, dict) and v.get("type") == "CHART"]
        assert tiles and set(tiles) <= charts
        placed |= set(tiles)
        names = {f["name"] for f in dashboard["metadata"]["native_filter_configuration"]}
        assert names == {"Crop year", "Season", "Region", "Crop"}
    assert placed == charts  # every chart is on a dashboard
