"""A crop season stays one farmer's, in one place, at a stage it has really reached, and is counted once."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from openg2p_registry_core.errors import G2PRegistryException
from openg2p_registry_core.schemas.activity import ActivityInput, SearchAggregatesPayload
from openg2p_registry_core.services import G2PActivityOutboxService

pytestmark = pytest.mark.asyncio(loop_scope="session")

REG = "CropSown"
SHENO = "ET040611"      # Sheno town — North Shewa (OR), Oromia
TAHTAY = "ET010101"     # a woreda in Tigray
BASE = {"farmer_id": "FR-1", "plot_id": "LND-1", "crop_year": 2019, "season": "SEASON_MEHER", "crop": "CROP_TEFF"}


def act(activity_type, days_ago, **payload):
    return ActivityInput(register_mnemonic=REG, activity_type=activity_type,
                         occurred_at=datetime.utcnow().replace(microsecond=0) - timedelta(days=days_ago),
                         payload={**BASE, **payload})


async def _error(awaitable) -> G2PRegistryException:
    with pytest.raises(G2PRegistryException) as info:
        await awaitable
    return info.value


async def _season(database, plot="LND-1"):
    async with database.connect() as conn:
        return (await conn.execute(text(
            "SELECT * FROM g2p_activity_projection_crop_sown WHERE plot_id = :plot"), {"plot": plot})).mappings().one()


async def test_corrected_woreda_moves_the_season(service, clean, database):
    planned, _ = await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    sown, _ = await service.append(
        act("SOWN", 50, area_ha=1.0, seed_type="SEED_LOCAL", geo_lowest_level_value_id=SHENO), "da", "S")
    # A field visit states no woreda: it takes the season's (Sheno) when it is recorded.
    observed, _ = await service.append(
        act("GROWTH_OBSERVED", 20, growth_stage="GS_VEGETATIVE", crop_condition="CC_GOOD"), "da", "S")
    assert observed.geo_dimensions["woreda"]["code"] == SHENO

    # The plot is in Tigray: the planning and the sowing are corrected.
    await service.supersede(REG, planned.activity_id, "wrong woreda", "da", "S",
                            payload={**planned.payload, "geo_lowest_level_value_id": TAHTAY})
    await service.supersede(REG, sown.activity_id, "wrong woreda", "da", "S",
                            payload={**sown.payload, "geo_lowest_level_value_id": TAHTAY})

    season = await _season(database)
    assert season["geo_lowest_level_value_id"] == TAHTAY
    assert season["geo_dimensions"]["woreda"]["code"] == TAHTAY  # not the field visit's copy of Sheno
    assert season["geo_dimensions"]["region"]["name"] == "Tigray"


async def test_sowing_in_another_woreda_warns(service, clean):
    await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    sown, _ = await service.append(
        act("SOWN", 50, area_ha=1.0, seed_type="SEED_LOCAL", geo_lowest_level_value_id=TAHTAY), "da", "S")
    assert any("not the woreda" in warning for warning in sown.rule_warnings or [])

    other = {**BASE, "plot_id": "LND-2"}
    await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO, **{"plot_id": "LND-2"}),
                         "da", "S")
    same, _ = await service.append(
        ActivityInput(register_mnemonic=REG, activity_type="SOWN",
                      occurred_at=datetime.utcnow().replace(microsecond=0) - timedelta(days=50),
                      payload={**other, "area_ha": 1.0, "seed_type": "SEED_LOCAL",
                               "geo_lowest_level_value_id": SHENO}), "da", "S")
    assert not any("not the woreda" in warning for warning in same.rule_warnings or [])


async def test_a_season_is_one_farmers(service, clean, database):
    await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    error = await _error(service.append(act("LAND_PREPARED", 55, farmer_id="FR-2", preparation_method="LPM_OXEN"),
                                        "da", "S"))
    assert error.code == "ACT-ERR-022"
    assert "FR-1" in error.message and "FR-2" in error.message
    assert (await _season(database))["farmer_id"] == "FR-1"


async def test_no_current_sowing_no_growing_stage(service, clean, database):
    await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    sown, _ = await service.append(
        act("SOWN", 50, area_ha=1.0, seed_type="SEED_LOCAL", geo_lowest_level_value_id=SHENO), "da", "S")
    await service.append(act("GROWTH_OBSERVED", 20, growth_stage="GS_VEGETATIVE", crop_condition="CC_GOOD"),
                         "da", "S")
    assert (await _season(database))["stage"] == "GROWING"

    # The supervisor rejects the sowing: the season has not been sown, so it is not growing either.
    await service.verify(REG, sown.activity_id, "supervisor-1", "no crop on the plot", approve=False)
    season = await _season(database)
    assert season["stage"] == "PLANNED" and season["area_sown_ha"] is None


async def test_voided_sowing_after_harvest(service, clean, database):
    await service.append(act("PLANNED", 150, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    await service.append(act("LAND_PREPARED", 140, preparation_method="LPM_OXEN"), "da", "S")
    sown, _ = await service.append(
        act("SOWN", 120, area_ha=1.0, seed_type="SEED_LOCAL", geo_lowest_level_value_id=SHENO), "da", "S")
    await service.verify(REG, sown.activity_id, "supervisor-1")
    await service.append(act("HARVESTED", 2, area_ha=1.0, quantity_qt=10), "da", "S")
    await service.void(REG, sown.activity_id, "recorded on the wrong plot", "da")
    assert (await _season(database))["stage"] == "LAND_PREPARED"


async def test_replaced_season_is_counted_once(service, clean, database):
    teff, _ = await service.append(act("PLANNED", 30, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    await service.append(act("PLANNED", 20, area_ha=2.0, crop="CROP_BREAD_WHEAT", geo_lowest_level_value_id=SHENO,
                             replaces_crop_season_id=teff.context_id), "da", "S")
    await G2PActivityOutboxService().process_batch()

    [summary] = await service.search_aggregates(SearchAggregatesPayload(register_mnemonic=REG, subject_id="FR-1"))
    assert summary.aggregate_value["crop_seasons"] == 1
    assert summary.aggregate_value["planned_area_ha"] == 2.0
    assert list(summary.aggregate_value["by_crop"]) == ["CROP_BREAD_WHEAT"]

    async with database.connect() as conn:
        seasons = (await conn.execute(text("SELECT count(*) FROM csr_rpt_crop_season"))).scalar()
        woreda = (await conn.execute(text(
            "SELECT crop, crop_seasons, planned_area_ha FROM csr_rpt_crop_performance_woreda"))).all()
    assert seasons == 2  # the season list keeps both, with the replaced_by column
    assert [(r.crop, r.crop_seasons, float(r.planned_area_ha)) for r in woreda] == [("CROP_BREAD_WHEAT", 1, 2.0)]


async def test_summary_figures_are_rounded(service, clean):
    for plot, area in (("LND-1", 0.1), ("LND-2", 0.2)):
        await service.append(act("PLANNED", 60, plot_id=plot, area_ha=area, geo_lowest_level_value_id=SHENO),
                             "da", "S")
        await service.append(act("SOWN", 50, plot_id=plot, area_ha=area, seed_type="SEED_LOCAL",
                                 geo_lowest_level_value_id=SHENO), "da", "S")
    await G2PActivityOutboxService().process_batch()
    [summary] = await service.search_aggregates(SearchAggregatesPayload(register_mnemonic=REG, subject_id="FR-1"))
    assert summary.aggregate_value["by_crop"]["CROP_TEFF"]["area_sown_ha"] == 0.3  # not 0.30000000000000004


async def test_a_non_number_is_a_payload_error(service, clean):
    error = await _error(service.append(act("HARVESTED", 2, area_ha="abc", quantity_qt=10), "partner", "PARTNER"))
    assert error.code == "ACT-ERR-004"  # the schema reports it, not an unexpected error


async def test_replaces_only_where_a_season_starts(service, clean):
    await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    await service.append(act("SOWN", 50, area_ha=1.0, seed_type="SEED_LOCAL", geo_lowest_level_value_id=SHENO),
                         "da", "S")
    error = await _error(service.append(
        act("GROWTH_OBSERVED", 20, growth_stage="GS_VEGETATIVE", crop_condition="CC_GOOD",
            replaces_crop_season_id="c-1"), "da", "S"))
    assert error.code == "ACT-ERR-004"


async def test_other_codes_need_their_name(service, clean):
    error = await _error(service.append(
        act("PLANNED", 60, crop="CROP_OTHER", area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S"))
    assert error.code == "ACT-ERR-004" and "crop_other" in error.message
    await service.append(act("PLANNED", 60, crop="CROP_OTHER", crop_other="Fenugreek", area_ha=1.0,
                             geo_lowest_level_value_id=SHENO), "da", "S")

    await service.append(act("PLANNED", 60, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    await service.append(act("SOWN", 50, area_ha=1.0, seed_type="SEED_LOCAL", geo_lowest_level_value_id=SHENO),
                         "da", "S")
    pest = {"infestation_type": "INFT_PEST", "agent": "AGENT_OTHER", "severity": "SEV_LOW"}
    error = await _error(service.append(act("INFESTATION_REPORTED", 5, **pest), "da", "S"))
    assert error.code == "ACT-ERR-004" and "agent_other" in error.message
    # Two different "other" pests on one day are two reports; the same one twice is a duplicate.
    await service.append(act("INFESTATION_REPORTED", 5, agent_other="Termites", **pest), "da", "S")
    await service.append(act("INFESTATION_REPORTED", 5, agent_other="Crickets", **pest), "da", "S")
    duplicate = await _error(service.append(act("INFESTATION_REPORTED", 5, agent_other="Termites", **pest),
                                            "da", "S"))
    assert duplicate.code == "ACT-ERR-011"

    error = await _error(service.append(act("DAMAGE_REPORTED", 5, cause="DMG_OTHER", loss_percent=10), "da", "S"))
    assert error.code == "ACT-ERR-004" and "cause_other" in error.message
    await service.append(act("DAMAGE_REPORTED", 5, cause="DMG_OTHER", cause_other="Lightning", loss_percent=10),
                         "da", "S")


async def test_yield_is_read_only(database):
    async with database.connect() as conn:
        read_only = (await conn.execute(text(
            "SELECT payload_schema -> 'properties' -> 'yield_qt_per_ha' ->> 'readOnly' FROM g2p_activity_types "
            "WHERE activity_type = 'HARVESTED'"))).scalar()
    assert read_only == "true"


async def test_crop_year_outside_the_activity_date_warns(service, clean):
    from openg2p_registry_core.services import g2p_activity_domain_service

    if not hasattr(g2p_activity_domain_service, "call_validate"):
        pytest.skip("this registry-platform build does not pass the activity's date to validate")
    # Crop year 2019 EC is the harvest's year; 2026 (Gregorian) or 2018 (the sowing year) is a mistake.
    gregorian, _ = await service.append(
        act("PLANNED", 60, crop_year=2026, area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    assert any("outside crop year 2026" in warning for warning in gregorian.rule_warnings or [])
    right, _ = await service.append(
        act("PLANNED", 60, plot_id="LND-2", area_ha=1.0, geo_lowest_level_value_id=SHENO), "da", "S")
    assert not any("outside crop year" in warning for warning in right.rule_warnings or [])
