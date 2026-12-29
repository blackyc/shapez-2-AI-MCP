"""Obstacle-aware orthogonal belt routing on one base layer.

Pure planning helpers: callers supply occupancy and terrain.  The A* state keeps
the heading so it can honour source/sink port directions without a U-turn.
"""
from __future__ import annotations
import heapq

DIRS = {"E": (1, 0), "S": (0, 1), "W": (-1, 0), "N": (0, -1)}
OPPOSITE = {"E": "W", "W": "E", "S": "N", "N": "S"}


def astar_route(start, goal, first_dir, last_dir, blocked, allowed=None, max_expanded=30000):
    """Return [(x,y), ...] including both endpoints, or None if no route exists.

    `blocked` cells may never be entered. `allowed`, when supplied, is the set of
    buildable cells. The first step must travel `first_dir`; arrival at goal must
    travel `last_dir`. Straight moves cost 1, turns add a turn penalty plus a small
    directional change, so equivalent-length detours prefer fewer bends.
    """
    start, goal = tuple(start), tuple(goal)
    if first_dir not in DIRS or last_dir not in DIRS:
        raise ValueError("first_dir and last_dir must be E, S, W or N")
    blocked, allowed = set(blocked or ()), None if allowed is None else set(allowed)
    if start == goal:
        return [start] if first_dir == last_dir and start not in blocked and (allowed is None or start in allowed) else None
    def free(cell):
        return cell not in blocked and (allowed is None or cell in allowed)
    if not free(start) or not free(goal):
        return None
    # heuristic: Manhattan distance plus lower bound on extra turning distance
    def h(x, y):
        return abs(x - goal[0]) + abs(y - goal[1])
    sx, sy = start
    first = DIRS[first_dir]
    nxt = (sx + first[0], sy + first[1])
    if not free(nxt):
        return None
    heap = [(h(*nxt) + 1, 1, 0, nxt[0], nxt[1], first_dir)]
    best = {nxt + (first_dir,): (1, None)}
    parents = {}
    counter = 0
    expanded = 0
    while heap and expanded < max_expanded:
        f, g, _, x, y, heading = heapq.heappop(heap)
        if best.get((x, y, heading), (None,))[0] != g:
            continue
        expanded += 1
        if (x, y) == goal:
            if heading != last_dir:
                continue
            path = [(x, y)]
            state = (x, y, heading)
            while state in parents:
                state = parents[state]
                path.append(state[:2])
            path.reverse()
            # Reconstruction starts at the first step; the caller's start cell is also part of the route.
            if path[0] != start:
                path.insert(0, start)
            return path
        for d, (dx, dy) in DIRS.items():
            if d == OPPOSITE[heading]:
                continue
            nx, ny = x + dx, y + dy
            if not free((nx, ny)):
                continue
            ng = g + 1 + (3 if d != heading else 0) + (1 if d != last_dir else 0)
            state = (nx, ny, d)
            if (nx, ny) == goal and d != last_dir:
                continue
            if ng < best.get(state, (10**12,))[0]:
                best[state] = (ng, (x, y, heading))
                parents[state] = (x, y, heading)
                counter += 1
                heapq.heappush(heap, (ng + h(nx, ny), ng, counter, nx, ny, d))
    return None


def route_length(path):
    return max(0, len(path) - 1)


def needs_reroute(check):
    """True when preflight found an obstacle, exit conflict or dangling endpoint."""
    if check is None:
        return False
    return bool(check.get("conflict_count", 0) or check.get("orphan_count", 0))


def path_segment_ok(path):
    if not path:
        return False
    for a, b in zip(path, path[1:]):
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1:
            return False
    return True
