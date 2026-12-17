"""Uniform cost planner. Operators describe what the agent believes an action will achieve."""
import heapq
from dataclasses import dataclass
from itertools import count


@dataclass(frozen=True)
class Op:
    name: str
    needs: dict
    expects: dict
    cost: int = 1
    waits: bool = False


OPS = [
    Op("check_identity", {"identity": "unknown"}, {"identity": "unique", "identity_checked": True}),
    Op("enrich_profile", {"identity": "unique", "profile": "incomplete", "enrichable": True},
       {"profile": "complete"}, cost=2),
    Op("ask_profile", {"identity": "unique", "profile": "incomplete", "contact": True,
                       "profile_asked": "no"}, {"profile_asked": "yes"}, cost=3),
    Op("wait_for_profile", {"profile": "incomplete", "profile_asked": "yes", "profile_reply": False},
       {"profile_reply": True}, cost=2, waits=True),
    Op("record_profile", {"profile": "incomplete", "profile_reply": True}, {"profile": "complete"}),
    Op("select_documents", {"identity": "unique", "profile": "complete", "docs": "unknown"},
       {"docs": "outstanding"}),
    Op("switch_contact", {"contact": False, "alternate": True}, {"contact": True}),
    Op("send_welcome", {"docs": "outstanding", "contact": True, "welcomed": False},
       {"welcomed": True, "asked": True}),
    Op("send_followup", {"docs": "outstanding", "contact": True, "welcomed": True, "asked": False,
                         "followups_left": True}, {"asked": True}, cost=2),
    Op("wait_for_documents", {"docs": "outstanding", "asked": True}, {"docs": "to_review"},
       cost=2, waits=True),
    Op("review_documents", {"docs": "to_review"}, {"docs": "accepted"}),
    Op("activate", {"docs": "accepted", "welcomed": True}, {"status": "active"}),
    Op("close_duplicate", {"identity": "duplicate"}, {"status": "duplicate"}),
    Op("hand_off", {"identity_checked": True}, {"status": "needs_human"}),
]

# Ordered by preference. A lower goal is considered only when no route reaches a higher one.
GOALS = ("active", "duplicate", "needs_human")


def find_plan(facts, goal, blocked=frozenset()):
    """Return the cheapest list of operators that reaches the goal status, or None."""
    order = count()
    queue = [(0, next(order), dict(facts), [])]
    seen = set()
    while queue:
        cost, _, state, path = heapq.heappop(queue)
        if state["status"] == goal:
            return path
        key = frozenset(state.items())
        if key in seen:
            continue
        seen.add(key)
        for op in OPS:
            if op.name not in blocked and all(state.get(k) == v for k, v in op.needs.items()):
                heapq.heappush(queue, (cost + op.cost, next(order), {**state, **op.expects}, path + [op]))
    return None


def choose(facts, blocked=frozenset()):
    """Return the best reachable goal and the plan that reaches it."""
    for goal in GOALS:
        path = find_plan(facts, goal, blocked)
        if path is not None:
            return goal, path
    raise RuntimeError("no goal is reachable")
