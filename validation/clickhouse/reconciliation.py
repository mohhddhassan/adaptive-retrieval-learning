"""Bounded transition from the archived course plan to the current one."""
import hashlib
import json
from pathlib import Path
import re

import yaml

DIRECTORY = Path(__file__).resolve().parent / "evidence"
VERSION = 2


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def transition():
    rules = yaml.safe_load((DIRECTORY / "transition.yaml").read_text())
    raw = (DIRECTORY / "v1.yaml").read_bytes()
    if digest(raw) != rules["v1_sha256"]:
        raise ValueError("archived plan digest differs")
    old = yaml.safe_load(raw)
    registry = rules["project_to_input_sha256"]
    if (old["version"] != 1 or rules["from_version"] != 1 or rules["to_version"] != VERSION
            or len(registry) != 6 or len(set(registry.values())) != 6
            or not all(re.fullmatch("[0-9a-f]{64}", k) for k in (*registry, *registry.values()))):
        raise ValueError("invalid plan transition or input registry")
    return old["items"], rules


def verify_transition(rows, entries):
    """Check every transition and annotate rows with independent review metadata."""
    previous, rules = transition()
    old = {r["id"]: r for r in previous}
    edits, links = rules["content"], rules["links"]
    if (len(old) != len(previous) or old.keys() != entries.keys() or len(rows) != len(old)
            or len(edits) != 12 or len(links) != 35 or (edits.keys() | links.keys()) - old.keys()):
        raise ValueError("unexpected migration inventory")
    notes = rules["scope_notes"]
    if (len(notes) != 5 or notes.keys() - old.keys() or notes.keys() & edits.keys()
            or (edits.keys() | notes.keys()) & links.keys()):
        raise ValueError("unexpected review categories")
    for row in rows:
        key = row["id"]
        original = old[key]
        # Version 1 hashed the review flag. All archived items were drafts.
        changed = canonical(dict(entries[key], reviewed=False)) != original["sha256"]
        if changed != (key in edits) or (changed and (
                edits[key]["sha256"] != row["sha256"] or not edits[key]["reason"].strip())):
            raise ValueError(f"unreconciled content for {key}")
        change = links.get(key, {})
        optional = change.get("supplementary", [])
        required = [n for n in original["experiments"] if n not in optional] + change.get("add", [])
        if (required != row["experiments"] or optional != row.get("supplementary", [])
                or change.get("supporting_sources", []) != row.get("supporting_sources", [])
                or (key in links and not any(change.values()))):
            raise ValueError(f"unreconciled links for {key}")
        if not isinstance(entries[key]["reviewed"], bool):
            raise ValueError(f"invalid review flag for {key}")
        if key in ("clickhouse.backup.q3", "clickhouse.scenario.upgrade.q3"):
            category = "material-change"
        elif changed:
            category = "clarification"
        elif key in notes or not required or (change and not change["add"] and not optional):
            category = "documentation"
        elif change:
            category = "additional-link"
        else:
            category = "unchanged"
        binding = dict(required=sorted(required), supplementary=sorted(optional),
                       supporting_sources=sorted(row.get("supporting_sources", [])), method=row["method"])
        reviewed = entries[key]["reviewed"]
        row.update(reviewed=reviewed, status="reviewed" if reviewed else "pending",
                   transition=category, previous_sha256=original["sha256"],
                   previous_experiments=original["experiments"],
                   mapping_sha256=canonical(binding),
                   review_sha256=canonical(dict(id=key, reviewed=reviewed)),
                   scope_note=notes.get(key, edits.get(key, {}).get("reason", "")))


def historical_input(project, sha256, rules):
    expected = rules["project_to_input_sha256"].get(digest(project.encode()))
    if expected is not None and expected != sha256:
        raise ValueError("historical input changed, supply the original bytes")
    return expected is not None


def provenance(name, profile, historical):
    if not historical:
        return "current"
    if name == "backup" or (name == "mismatch" and profile == "standard"):
        return "archived"
    return "reused"
