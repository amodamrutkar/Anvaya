"""
sutradhar_api/routers/graph.py
Community, neighborhood, path, role, bridge, and mule chain endpoints.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from sutradhar_api.auth import require_action
from sutradhar_api.models import UserInfo
from sutradhar_api.store import get_store
from sutradhar_graph.paths import neighborhood as graph_neighborhood
from sutradhar_graph.paths import shortest_path

router = APIRouter(tags=["graph"])


def _resolve_graph_node_id(entity_id: str, store) -> str | None:
    """Resolve an ER entity ID or graph node ID to the matching node ID in store.graph_data."""
    nodes = store.graph_data.get("nodes", [])
    node_ids = {n.get("id") for n in nodes}
    if entity_id in node_ids:
        return entity_id

    ent = store.entities.get(entity_id)
    if not ent:
        return None

    etype = ent.get("entity_type")
    cname = (ent.get("canonical_name") or "").strip()
    if etype == "PHONE" and f"PHONE:{cname}" in node_ids:
        return f"PHONE:{cname}"
    if etype == "ACCOUNT" and f"ACCOUNT:{cname}" in node_ids:
        return f"ACCOUNT:{cname}"
    if etype == "VEHICLE" and f"VEHICLE:{cname}" in node_ids:
        return f"VEHICLE:{cname}"

    if etype == "PERSON" and cname:
        cname_lower = cname.lower()
        for n in nodes:
            if n.get("type") == "PERSON" and (n.get("label") or "").strip().lower() == cname_lower:
                return n.get("id")
    return None


# ─────────────────────────────────────────────────────────────
# Communities
# ─────────────────────────────────────────────────────────────


@router.get("/graph/communities")
def get_communities(
    user: Annotated[UserInfo, Depends(require_action("GRAPH_VIEW"))],
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    store = get_store()
    store.record_audit(
        actor=user.user_id,
        role=user.role.value,
        action="COMMUNITIES_VIEW",
        summary=f"Listed communities (offset={offset}, limit={limit}).",
    )
    all_communities = list(store.communities.values())
    return all_communities[offset : offset + limit]


@router.get("/graph/communities/{community_id}")
def get_community(
    community_id: str,
    user: Annotated[UserInfo, Depends(require_action("GRAPH_VIEW"))],
):
    store = get_store()
    community = store.communities.get(community_id)
    if not community:
        raise HTTPException(
            status_code=404,
            detail={
                "error": {"code": "NOT_FOUND", "message": f"Community {community_id!r} not found."}
            },
        )
    # Enrich with roles and actual subgraph nodes/edges from store.graph_data
    community_roles = [r for r in store.roles if r.get("community_id") == community_id]
    member_ids = set(community.get("members", []))
    all_nodes = {n["id"]: n for n in store.graph_data.get("nodes", []) if "id" in n}
    all_edges = store.graph_data.get("edges", [])

    # Collect member nodes + 1-hop operational context nodes (excluding WEAK address hubs)
    included_ids = set(member_ids) & set(all_nodes.keys())
    for e in all_edges:
        src, tgt = e.get("source"), e.get("target")
        if src in member_ids or tgt in member_ids:
            if e.get("type") == "LIVES_AT" and e.get("strength") == "WEAK":
                continue
            if src in all_nodes:
                included_ids.add(src)
            if tgt in all_nodes:
                included_ids.add(tgt)

    sub_nodes = []
    for nid in sorted(included_ids):
        n = dict(all_nodes[nid])
        ent = store.entities.get(nid)
        if ent and not n.get("label"):
            n["label"] = ent.get("canonical_name", nid)
        sub_nodes.append(n)

    sub_edges = [
        e
        for e in all_edges
        if e.get("source") in included_ids
        and e.get("target") in included_ids
        and not (e.get("type") == "LIVES_AT" and e.get("strength") == "WEAK")
    ]

    result = dict(community)
    result["roles"] = community_roles
    result["role_disclaimer"] = "Candidate structural role — requires investigator review."
    result["nodes"] = sub_nodes[:200]
    result["edges"] = sub_edges[:200]
    store.record_audit(
        actor=user.user_id,
        role=user.role.value,
        action="COMMUNITY_VIEW",
        summary=f"Viewed community {community_id} ({len(result['nodes'])} nodes, {len(result['edges'])} edges).",
    )
    return result


# ─────────────────────────────────────────────────────────────
# Subgraph / path
# ─────────────────────────────────────────────────────────────


@router.get("/graph/entity/{entity_id}/neighborhood")
def get_neighborhood(
    entity_id: str,
    user: Annotated[UserInfo, Depends(require_action("GRAPH_VIEW"))],
    hops: int = Query(2, ge=1, le=5),
    limit: int = Query(50, ge=1, le=200),
):
    store = get_store()
    entity = store.entities.get(entity_id)
    graph_nodes_map = {n["id"]: n for n in store.graph_data.get("nodes", []) if "id" in n}

    if not entity and entity_id not in graph_nodes_map:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "NOT_FOUND", "message": f"Entity {entity_id!r} not found."}},
        )

    resolved_id = _resolve_graph_node_id(entity_id, store)
    if resolved_id and resolved_id in graph_nodes_map:
        sub = graph_neighborhood(store.graph_data, resolved_id, hops=hops)
        raw_nodes = sub.get("nodes", [])
        raw_edges = sub.get("edges", [])
    else:
        # Clean empty-network response for isolated ER entities with no graph edges
        focal_node = {
            "id": entity_id,
            "entity_id": entity_id,
            "type": entity.get("entity_type", "PERSON") if entity else "PERSON",
            "label": entity.get("canonical_name", entity_id) if entity else entity_id,
            "canonical_name": entity.get("canonical_name", entity_id) if entity else entity_id,
            "attributes": {
                "agencies": entity.get("agencies", []) if entity else [],
                "districts": entity.get("districts", []) if entity else [],
                "record_ids": entity.get("record_ids", []) if entity else [],
                "status": entity.get("status", "ACTIVE") if entity else "ACTIVE",
            },
        }
        raw_nodes = [focal_node]
        raw_edges = []

    bounded_nodes = []
    for n in raw_nodes[:limit]:
        nid = n.get("id") or n.get("entity_id")
        ent_match = store.entities.get(nid)
        node_out = dict(n)
        node_out.setdefault("id", nid)
        node_out.setdefault("entity_id", nid)
        if not node_out.get("label"):
            node_out["label"] = ent_match.get("canonical_name", nid) if ent_match else nid
        node_out.setdefault("canonical_name", node_out["label"])
        bounded_nodes.append(node_out)

    included_node_ids = {n["id"] for n in bounded_nodes}
    bounded_edges = [
        e
        for e in raw_edges
        if e.get("source") in included_node_ids and e.get("target") in included_node_ids
    ][:limit]

    store.record_audit(
        actor=user.user_id,
        role=user.role.value,
        action="NEIGHBORHOOD_VIEW",
        summary=(
            f"Viewed neighborhood for {entity_id} (resolved={resolved_id}, hops={hops}): "
            f"{len(bounded_nodes)} nodes, {len(bounded_edges)} edges."
        ),
    )
    return {
        "entity_id": entity_id,
        "resolved_node_id": resolved_id or entity_id,
        "hops": hops,
        "nodes": bounded_nodes,
        "edges": bounded_edges,
    }


@router.get("/graph/path")
def get_graph_path(
    user: Annotated[UserInfo, Depends(require_action("GRAPH_VIEW"))],
    from_id: str = Query(..., alias="from"),
    to_id: str = Query(..., alias="to"),
    max_hops: int = Query(5, ge=1, le=10),
):
    store = get_store()
    path_result = shortest_path(store.graph_data, from_id, to_id)
    found = path_result.get("found", False)
    path_nodes = path_result.get("path", [])
    traversed_edges = path_result.get("edges", [])

    hops = max(0, len(path_nodes) - 1) if path_nodes else 0
    if found and hops > max_hops:
        found = False
        path_nodes = []
        traversed_edges = []
        hops = 0

    nodes_map = {n["id"]: n for n in store.graph_data.get("nodes", [])}
    nodes = [nodes_map[nid] for nid in path_nodes if nid in nodes_map]

    evidence: list[str] = []
    for e in traversed_edges:
        for ev_item in e.get("evidence", []):
            if ev_item not in evidence:
                evidence.append(ev_item)

    store.record_audit(
        actor=user.user_id,
        role=user.role.value,
        action="GRAPH_PATH_VIEW",
        summary=f"Queried path between {from_id} and {to_id}: found={found}, hops={hops}",
        purpose="INVESTIGATION",
    )

    return {
        "from_id": from_id,
        "to_id": to_id,
        "found": found,
        "hops": hops,
        "path": path_nodes,
        "nodes": nodes,
        "edges": traversed_edges,
        "evidence": evidence,
        "requires_investigator_review": True,
    }


# ─────────────────────────────────────────────────────────────
# Roles, bridges, mules
# ─────────────────────────────────────────────────────────────


@router.get("/roles")
def get_roles(
    user: Annotated[UserInfo, Depends(require_action("GRAPH_VIEW"))],
    community_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    store = get_store()
    roles = store.roles
    if community_id:
        roles = [r for r in roles if r.get("community_id") == community_id]
    store.record_audit(
        actor=user.user_id,
        role=user.role.value,
        action="GRAPH_ROLES_VIEW",
        summary=f"Viewed graph roles (offset={offset}, limit={limit}).",
        purpose="INVESTIGATION",
    )
    return roles[offset : offset + limit]


@router.get("/bridges")
def get_bridges(
    user: Annotated[UserInfo, Depends(require_action("GRAPH_VIEW"))],
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    store = get_store()
    bridges = store.bridges
    store.record_audit(
        actor=user.user_id,
        role=user.role.value,
        action="GRAPH_BRIDGES_VIEW",
        summary=f"Viewed graph bridges (offset={offset}, limit={limit}).",
        purpose="INVESTIGATION",
    )
    return bridges[offset : offset + limit]


@router.get("/mule/chains")
def get_mule_chains(
    user: Annotated[UserInfo, Depends(require_action("MULE_VIEW"))],
    community_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    store = get_store()
    chains = store.mule_chains
    if community_id:
        chains = [c for c in chains if c.get("community_id") == community_id]
    return chains[offset : offset + limit]
