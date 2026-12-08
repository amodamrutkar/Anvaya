"""
tests/test_graph.py
Tests for graph read endpoints: communities, neighborhood, path, roles, bridges, and mule chains.
"""

import pytest

from sutradhar_api.store import get_store


@pytest.mark.asyncio
async def test_graph_communities(client):
    r = await client.get("/graph/communities", headers={"X-Demo-User": "analyst1"})
    assert r.status_code == 200
    data = r.json()
    assert isinstance(data, list)
    assert len(data) > 0


@pytest.mark.asyncio
async def test_graph_community_detail(client):
    store = get_store()
    comm_id = next(iter(store.communities))
    r = await client.get(f"/graph/communities/{comm_id}", headers={"X-Demo-User": "analyst1"})
    assert r.status_code == 200
    data = r.json()
    assert data["community_id"] == comm_id
    assert "roles" in data


@pytest.mark.asyncio
async def test_graph_neighborhood(client):
    store = get_store()
    eid = next(iter(store.entities))
    r = await client.get(f"/graph/entity/{eid}/neighborhood", headers={"X-Demo-User": "analyst1"})
    assert r.status_code == 200
    data = r.json()
    assert "nodes" in data
    assert "edges" in data


@pytest.mark.asyncio
async def test_graph_path(client):
    r = await client.get(
        "/graph/path?from=P-000045&to=P-000046", headers={"X-Demo-User": "analyst1"}
    )
    assert r.status_code == 200
    data = r.json()
    assert "path" in data


@pytest.mark.asyncio
async def test_roles_bridges_mules(client):
    r_roles = await client.get("/roles", headers={"X-Demo-User": "analyst1"})
    assert r_roles.status_code == 200
    assert isinstance(r_roles.json(), list)

    r_bridges = await client.get("/bridges", headers={"X-Demo-User": "analyst1"})
    assert r_bridges.status_code == 200
    assert isinstance(r_bridges.json(), list)

    r_mules = await client.get("/mule/chains", headers={"X-Demo-User": "analyst1"})
    assert r_mules.status_code == 200
    assert isinstance(r_mules.json(), list)


@pytest.mark.asyncio
async def test_distinct_entity_neighborhoods_and_bounds(client):
    """Verify P-000007, P-000003, and P-000001 return distinct entity-specific graphs."""
    headers = {"X-Demo-User": "analyst1"}

    store = get_store()
    store.entities["P-ISO-TEST"] = {
        "entity_id": "P-ISO-TEST",
        "entity_type": "PERSON",
        "canonical_name": "Isolated Citizen",
        "agencies": ["STATE_POLICE"],
        "districts": ["Thane"],
        "record_ids": [],
        "status": "ACTIVE",
    }
    try:
        r_isolated = await client.get("/graph/entity/P-ISO-TEST/neighborhood?hops=2", headers=headers)
        assert r_isolated.status_code == 200
        d_isolated = r_isolated.json()
        # Isolated entity returns clean empty edges, never falls back to COM-001
        assert d_isolated["edges"] == []
        assert len(d_isolated["nodes"]) == 1
        assert d_isolated["nodes"][0]["id"] == "P-ISO-TEST"
    finally:
        store.entities.pop("P-ISO-TEST", None)

    r_rakesh = await client.get("/graph/entity/P-000007/neighborhood?hops=2", headers=headers)
    r_ravi = await client.get("/graph/entity/P-000003/neighborhood?hops=2", headers=headers)
    r_mahendra = await client.get("/graph/entity/P-000001/neighborhood?hops=2", headers=headers)

    assert r_rakesh.status_code == 200
    assert r_ravi.status_code == 200
    assert r_mahendra.status_code == 200

    d_rakesh = r_rakesh.json()
    d_ravi = r_ravi.json()
    d_mahendra = r_mahendra.json()

    rakesh_ids = {n["id"] for n in d_rakesh["nodes"]}
    ravi_ids = {n["id"] for n in d_ravi["nodes"]}
    mahendra_ids = {n["id"] for n in d_mahendra["nodes"]}

    assert "P-000007" in rakesh_ids
    assert "P-000003" in ravi_ids
    assert "P-000001" in mahendra_ids
    assert rakesh_ids != ravi_ids
    assert rakesh_ids != mahendra_ids

    # Rakesh should have real edges and human-readable labels (never raw ENT- fallback)
    assert len(d_rakesh["edges"]) > 0
    for node in d_rakesh["nodes"]:
        assert node.get("label")
    for edge in d_rakesh["edges"]:
        assert edge.get("type") != "CO-OCCURRENCE"

    # Bounds & 404 checks
    r_bad_hops = await client.get("/graph/entity/P-000007/neighborhood?hops=6", headers=headers)
    assert r_bad_hops.status_code == 422
    r_bad_limit = await client.get("/graph/entity/P-000007/neighborhood?limit=201", headers=headers)
    assert r_bad_limit.status_code == 422
    r_missing = await client.get("/graph/entity/NONEXISTENT-9999/neighborhood", headers=headers)
    assert r_missing.status_code == 404
    r_unauth = await client.get("/graph/entity/P-000007/neighborhood")
    assert r_unauth.status_code == 401


@pytest.mark.asyncio
async def test_community_detail_includes_real_nodes_and_edges(client):
    store = get_store()
    comm_id = next(iter(store.communities))
    r = await client.get(f"/graph/communities/{comm_id}", headers={"X-Demo-User": "analyst1"})
    assert r.status_code == 200
    data = r.json()
    assert len(data["nodes"]) > 0
    assert len(data["edges"]) > 0
    assert "requires investigator review" in data.get("role_disclaimer", "").lower()
    for edge in data["edges"]:
        assert edge.get("type") != "CO-OCCURRENCE"
