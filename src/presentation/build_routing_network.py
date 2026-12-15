#!/usr/bin/env python3
"""
Build routing graph from edges.geojson and stairs.geojson, export combined virtual_layers.geojson
and render an interactive 3D view (Plotly) with edge weights labeled near stairs.

Usage example:
  python build_routing_network.py --edges edges.geojson --stairs stairs.geojson --rooms rooms.geojson --floor-height 3.0 --output virtual_layers.geojson --view

Dependencies: shapely, networkx, numpy, plotly
"""

import json
import math
import argparse
import os
from collections import defaultdict

from shapely.geometry import LineString, Point, MultiPoint, Polygon
from shapely.ops import split
import networkx as nx
import numpy as np
import datetime

try:
    import plotly.graph_objects as go
except Exception:
    go = None


def load_geojson(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def lines_from_edges(geojson):
    out = []
    for feat in geojson.get('features', []):
        geom = feat.get('geometry') or {}
        props = feat.get('properties', {}) or {}
        floor = props.get('floor') or props.get('flooor') or None
        gtype = geom.get('type')
        coords = geom.get('coordinates')
        if not coords:
            continue
        if gtype == 'MultiLineString':
            for part in coords:
                out.append({'line': LineString(part), 'floor': floor, 'properties': props})
        elif gtype == 'LineString':
            out.append({'line': LineString(coords), 'floor': floor, 'properties': props})
    return out


def split_lines_at_intersections(lines):
    # For each line, collect intersection points with other lines and split on them.
    results = []
    n = len(lines)
    for i, item in enumerate(lines):
        line = item['line']
        floor = item['floor']
        props = item['properties']
        pts = []
        for j, other in enumerate(lines):
            if i == j:
                continue
            inter = line.intersection(other['line'])
            if inter.is_empty:
                continue
            # Normalize different intersection geometry types and extract points
            if inter.geom_type == 'Point':
                pts.append(inter)
            elif inter.geom_type == 'LineString' or inter.geom_type == 'MultiLineString':
                # overlapping segment; include endpoints
                try:
                    pts.append(Point(list(inter.coords)[0]))
                    pts.append(Point(list(inter.coords)[-1]))
                except Exception:
                    pass
            else:
                # For MultiPoint, GeometryCollection, or other containers, iterate geoms
                if hasattr(inter, 'geoms'):
                    for g in inter.geoms:
                        if g.is_empty:
                            continue
                        if g.geom_type == 'Point':
                            pts.append(g)
                        elif g.geom_type == 'LineString' or g.geom_type == 'MultiLineString':
                            try:
                                pts.append(Point(list(g.coords)[0]))
                                pts.append(Point(list(g.coords)[-1]))
                            except Exception:
                                pass
                        elif hasattr(g, 'geoms'):
                            # nested collections: try to extract points
                            for gg in getattr(g, 'geoms', []):
                                if gg.geom_type == 'Point':
                                    pts.append(gg)
        if pts:
            # deduplicate points
            seen = set()
            mpts = []
            for p in pts:
                key = (round(p.x, 6), round(p.y, 6))
                if key not in seen:
                    seen.add(key)
                    mpts.append(p)
            try:
                mp = MultiPoint(mpts)
                parts = list(split(line, mp))
            except Exception:
                parts = [line]
        else:
            parts = [line]
        for part in parts:
            if part.length > 0:
                results.append({'line': part, 'floor': floor, 'properties': props})
    return results


def build_graph_from_segments(segments, coord_precision=3):
    G = nx.Graph()
    nodes = {}  # key -> node_id
    nodes_data = {}  # node_id -> {x,y,floor}
    next_id = 0

    def add_node(x, y, floor):
        nonlocal next_id
        key = (round(float(x), coord_precision), round(float(y), coord_precision), None if floor is None else int(float(floor)))
        if key in nodes:
            return nodes[key]
        nid = next_id
        next_id += 1
        nodes[key] = nid
        nodes_data[nid] = {'x': float(x), 'y': float(y), 'floor': key[2]}
        return nid

    for seg in segments:
        line = seg['line']
        floor = seg['floor']
        props = seg.get('properties', {})
        coords = list(line.coords)
        # split polyline into consecutive segments between vertices
        for a, b in zip(coords[:-1], coords[1:]):
            n1 = add_node(a[0], a[1], floor)
            n2 = add_node(b[0], b[1], floor)
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            if n1 == n2:
                continue
            # If edge already exists, keep the smaller weight
            if G.has_edge(n1, n2):
                if G[n1][n2].get('weight', float('inf')) <= length:
                    continue
            G.add_edge(n1, n2, weight=length, geometry=[(a[0], a[1]), (b[0], b[1])], floor=floor, type='corridor')
    return G, nodes_data


def add_stairs(G, nodes_data, stairs_geojson, floor_height=3.0, coord_precision=3):
    # Map existing nodes by rounded (x,y,floor)
    lookup = {}
    for nid, nd in nodes_data.items():
        key = (round(nd['x'], coord_precision), round(nd['y'], coord_precision), None if nd['floor'] is None else int(nd['floor']))
        lookup[key] = nid

    next_id = max(nodes_data.keys()) + 1 if nodes_data else 0
    groups = defaultdict(list)  # group_id -> list of (floor, x, y, node_id)

    for feat in stairs_geojson.get('features', []):
        props = feat.get('properties', {}) or {}
        geom = feat.get('geometry') or {}
        coords = geom.get('coordinates')
        if not coords:
            continue
        x, y = float(coords[0]), float(coords[1])
        floor = props.get('floor') or None
        gid = props.get('group_id') or props.get('group') or None
        key = (round(x, coord_precision), round(y, coord_precision), None if floor is None else int(float(floor)))
        if key in lookup:
            nid = lookup[key]
        else:
            nid = next_id
            next_id += 1
            nodes_data[nid] = {'x': x, 'y': y, 'floor': None if floor is None else int(float(floor))}
            lookup[key] = nid
        groups[gid].append((int(float(floor)) if floor is not None else None, x, y, nid))

    # connect adjacent floors within each group
    for gid, items in groups.items():
        # group by floor
        byfloor = {f: (x, y, nid) for (f, x, y, nid) in items if f is not None}
        floors = sorted(byfloor.keys())
        for f in floors:
            f2 = f + 1
            if f2 in byfloor:
                x1, y1, n1 = byfloor[f]
                x2, y2, n2 = byfloor[f2]
                horizontal = math.hypot(x2 - x1, y2 - y1)
                vertical = floor_height
                length3 = math.hypot(horizontal, vertical)
                # add edge both ways
                if not G.has_edge(n1, n2) or G[n1][n2].get('weight', float('inf')) > length3:
                    G.add_edge(n1, n2, weight=length3, geometry=[(x1, y1), (x2, y2)], floor=(f, f2), type='stair', group_id=gid)
    return G, nodes_data


def export_graph_geojson(G, nodes_data, out_path, floor_height=3.0):
    features = []
    for u, v, data in G.edges(data=True):
        n1 = nodes_data[u]
        n2 = nodes_data[v]
        f1 = n1.get('floor')
        f2 = n2.get('floor')
        # compute z as (floor-1)*floor_height if floor known
        def z_of(n):
            f = n.get('floor')
            if f is None:
                return 0.0
            return (int(f) - 1) * float(floor_height)
        z1 = z_of(n1)
        z2 = z_of(n2)
        geom = {
            'type': 'LineString',
            'coordinates': [
                [n1['x'], n1['y'], z1],
                [n2['x'], n2['y'], z2]
            ]
        }
        props = {
            'weight': float(data.get('weight', 0.0)),
            'floor_from': f1,
            'floor_to': f2,
            'type': data.get('type', 'corridor')
        }
        if 'group_id' in data:
            props['group_id'] = data['group_id']
        features.append({'type': 'Feature', 'properties': props, 'geometry': geom})
    gc = {'type': 'FeatureCollection', 'features': features}
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(gc, f, ensure_ascii=False, indent=2)
    return out_path


def visualize_3d(G, nodes_data, floor_height=3.0, out_html='network_3d.html', show=False, highlight_path=None):
    if go is None:
        print('Plotly not available, skipping visualization.')
        return None
    xs_corr, ys_corr, zs_corr = [], [], []
    xs_stair, ys_stair, zs_stair = [], [], []
    stair_labels = {'x': [], 'y': [], 'z': [], 'text': []}

    for u, v, data in G.edges(data=True):
        n1 = nodes_data[u]
        n2 = nodes_data[v]
        def z_of(n):
            f = n.get('floor')
            if f is None:
                return 0.0
            return (int(f) - 1) * float(floor_height)
        x1, y1, z1 = n1['x'], n1['y'], z_of(n1)
        x2, y2, z2 = n2['x'], n2['y'], z_of(n2)
        if data.get('type') == 'stair':
            xs_stair += [x1, x2, None]
            ys_stair += [y1, y2, None]
            zs_stair += [z1, z2, None]
            mx, my, mz = (x1 + x2) / 2.0, (y1 + y2) / 2.0, (z1 + z2) / 2.0
            stair_labels['x'].append(mx)
            stair_labels['y'].append(my)
            stair_labels['z'].append(mz)
            stair_labels['text'].append(f"{data.get('weight', 0.0):.1f} m")
        else:
            xs_corr += [x1, x2, None]
            ys_corr += [y1, y2, None]
            zs_corr += [z1, z2, None]

    fig = go.Figure()
    fig.add_trace(go.Scatter3d(x=xs_corr, y=ys_corr, z=zs_corr, mode='lines', name='corridors', line=dict(width=3, color='blue')))
    fig.add_trace(go.Scatter3d(x=xs_stair, y=ys_stair, z=zs_stair, mode='lines', name='stairs', line=dict(width=6, color='orange')))
    if stair_labels['x']:
        fig.add_trace(go.Scatter3d(x=stair_labels['x'], y=stair_labels['y'], z=stair_labels['z'], mode='text', text=stair_labels['text'], textposition='top center', name='weights'))

    # highlight route if provided (list of node ids)
    if highlight_path:
        xr, yr, zr = [], [], []
        def z_of(n):
            f = n.get('floor')
            if f is None:
                return 0.0
            return (int(f) - 1) * float(floor_height)
        for nid in highlight_path:
            nd = nodes_data.get(nid)
            if not nd:
                continue
            xr.append(nd['x'])
            yr.append(nd['y'])
            zr.append(z_of(nd))
        if xr:
            fig.add_trace(go.Scatter3d(x=xr, y=yr, z=zr, mode='lines+markers', name='route', line=dict(width=8, color='red'), marker=dict(size=3, color='red')))

    fig.update_layout(scene=dict(aspectmode='auto'), title='Indoor routing network (3D)')
    fig.write_html(out_html)
    if show:
        fig.show()
    return out_html


def nearest_node(nodes_data, x, y, floor=None):
    best = None
    bestd = float('inf')
    for nid, nd in nodes_data.items():
        if floor is not None and nd.get('floor') is not None and int(nd.get('floor')) != int(floor):
            continue
        d = math.hypot(nd['x'] - x, nd['y'] - y)
        if d < bestd:
            bestd = d
            best = nid
    return best, bestd


def route_between_nodes(G, nodes_data, start_nid, end_nid):
    try:
        path = nx.shortest_path(G, source=start_nid, target=end_nid, weight='weight')
        return path
    except Exception as e:
        print('No path found:', e)
        return None


def generate_instructions(path, nodes_data, G):
    if not path or len(path) < 2:
        return []
    instr = []
    prev_vec = None
    for a, b in zip(path[:-1], path[1:]):
        nd1 = nodes_data[a]
        nd2 = nodes_data[b]
        ex = G[a][b]
        w = ex.get('weight', 0.0)
        typ = ex.get('type', 'corridor')
        if typ == 'stair':
            dir_str = 'up' if (nd2.get('floor') or 0) > (nd1.get('floor') or 0) else 'down'
            instr.append(f"Take stairs {dir_str} from floor {nd1.get('floor')} to {nd2.get('floor')} — {w:.1f} m")
            prev_vec = None
            continue
        dx = nd2['x'] - nd1['x']
        dy = nd2['y'] - nd1['y']
        vec = (dx, dy)
        dist = w
        if prev_vec is None:
            instr.append(f"Walk {dist:.1f} m on floor {nd1.get('floor')}")
        else:
            # compute angle between prev_vec and vec
            def angle(u, v):
                ux, uy = u
                vx, vy = v
                nu = math.hypot(ux, uy)
                nv = math.hypot(vx, vy)
                if nu == 0 or nv == 0:
                    return 0.0
                cos = (ux * vx + uy * vy) / (nu * nv)
                cos = max(-1.0, min(1.0, cos))
                return math.degrees(math.acos(cos))
            a_deg = angle(prev_vec, vec)
            if a_deg < 30:
                instr.append(f"Continue for {dist:.1f} m")
            else:
                # left or right
                cross = prev_vec[0] * vec[1] - prev_vec[1] * vec[0]
                turn = 'left' if cross > 0 else 'right'
                instr.append(f"Turn {turn} and walk {dist:.1f} m")
        prev_vec = vec
    return instr


def find_room_centroid(rooms_geojson, room_name):
    for feat in rooms_geojson.get('features', []):
        props = feat.get('properties', {}) or {}
        name = props.get('name')
        if name == room_name:
            geom = feat.get('geometry') or {}
            coords = geom.get('coordinates')
            if not coords:
                continue
            # assume Polygon
            try:
                poly = Polygon(coords[0])
                c = poly.centroid
                floor = props.get('floor') or props.get('flooor') or None
                return (c.x, c.y, floor)
            except Exception:
                continue
    return None


def parse_coord_str(s):
    # expected 'x,y' or 'x,y,floor'
    if not s:
        return None
    parts = [p.strip() for p in s.split(',')]
    if len(parts) < 2:
        return None
    try:
        x = float(parts[0])
        y = float(parts[1])
    except Exception:
        return None
    floor = None
    if len(parts) >= 3:
        try:
            floor = int(float(parts[2]))
        except Exception:
            floor = None
    return (x, y, floor)


def find_nearest_edge(G, nodes_data, x, y, floor=None):
    # returns (u, v, data, min_dist, projected_point)
    best = None
    bestd = float('inf')
    best_proj = None
    for u, v, data in G.edges(data=True):
        n1 = nodes_data[u]
        n2 = nodes_data[v]
        n1f = n1.get('floor')
        n2f = n2.get('floor')
        if floor is not None:
            # prefer edges that touch the requested floor
            if n1f is not None and n2f is not None and (int(n1f) != int(floor) and int(n2f) != int(floor)):
                continue
        line = LineString(data.get('geometry', [(n1['x'], n1['y']), (n2['x'], n2['y'])]))
        p = Point(x, y)
        d = p.distance(line)
        if d < bestd:
            bestd = d
            best = (u, v, data)
            try:
                proj = line.interpolate(line.project(p))
            except Exception:
                proj = Point((n1['x'] + n2['x']) / 2.0, (n1['y'] + n2['y']) / 2.0)
            best_proj = proj
    if best is None:
        return None, None, None, None, None
    u, v, data = best
    return u, v, data, bestd, best_proj


def add_temporary_node_on_edge(G, nodes_data, u, v, x, y, floor=None):
    # Add a temporary node at (x,y) and connect to u and v. Returns (nid, created)
    # Check if a node already exists at coordinate
    for nid, nd in nodes_data.items():
        if abs(nd['x'] - x) < 1e-6 and abs(nd['y'] - y) < 1e-6 and nd.get('floor') == floor:
            return nid, False
    nid = max(nodes_data.keys()) + 1 if nodes_data else 0
    nodes_data[nid] = {'x': float(x), 'y': float(y), 'floor': floor}
    # connect to u and v
    n1 = nodes_data[u]
    n2 = nodes_data[v]
    d1 = math.hypot(n1['x'] - x, n1['y'] - y)
    d2 = math.hypot(n2['x'] - x, n2['y'] - y)
    G.add_edge(nid, u, weight=d1, geometry=[(x, y), (n1['x'], n1['y'])], floor=nodes_data[nid].get('floor'), type='temp')
    G.add_edge(nid, v, weight=d2, geometry=[(x, y), (n2['x'], n2['y'])], floor=nodes_data[nid].get('floor'), type='temp')
    return nid, True


def route_between_coords(G, nodes_data, x, y, floor=None):
    # find nearest edge and insert a temporary node there
    u, v, data, d, proj = find_nearest_edge(G, nodes_data, x, y, floor=floor)
    if u is None:
        return None, False
    if proj is None:
        px, py = x, y
    else:
        px, py = float(proj.x), float(proj.y)
    # choose floor if not provided
    if floor is None:
        f1 = nodes_data[u].get('floor')
        f2 = nodes_data[v].get('floor')
        floor = f1 if f1 == f2 else f1 or f2
    nid, created = add_temporary_node_on_edge(G, nodes_data, u, v, px, py, floor=floor)
    return nid, created


def pick_random_point_on_network(G, nodes_data):
    # pick an edge weighted by length
    edges = []
    weights = []
    for u, v, data in G.edges(data=True):
        w = float(data.get('weight', 0.0))
        if w <= 0:
            continue
        edges.append((u, v, data))
        weights.append(w)
    if not edges:
        return None
    weights = np.array(weights, dtype=float)
    probs = weights / weights.sum()
    idx = np.random.choice(len(edges), p=probs)
    u, v, data = edges[idx]
    n1 = nodes_data[u]
    n2 = nodes_data[v]
    t = np.random.rand()
    x = n1['x'] + t * (n2['x'] - n1['x'])
    y = n1['y'] + t * (n2['y'] - n1['y'])
    floor = n1.get('floor') if n1.get('floor') == n2.get('floor') else None
    return {'x': x, 'y': y, 'floor': floor, 'u': u, 'v': v}


def pick_random_point_on_path(G, nodes_data, path):
    # path is list of node ids; choose an edge along the path weighted by its weight
    edges = []
    weights = []
    for a, b in zip(path[:-1], path[1:]):
        if G.has_edge(a, b):
            w = float(G[a][b].get('weight', 0.0))
            if w <= 0:
                continue
            edges.append((a, b))
            weights.append(w)
    if not edges:
        return None
    weights = np.array(weights, dtype=float)
    probs = weights / weights.sum()
    idx = np.random.choice(len(edges), p=probs)
    a, b = edges[idx]
    n1 = nodes_data[a]
    n2 = nodes_data[b]
    t = np.random.rand()
    x = n1['x'] + t * (n2['x'] - n1['x'])
    y = n1['y'] + t * (n2['y'] - n1['y'])
    floor = n1.get('floor') if n1.get('floor') == n2.get('floor') else None
    return {'x': x, 'y': y, 'floor': floor, 'u': a, 'v': b}


def export_route_geojson(path_nodes, nodes_data, out_path, floor_height=3.0):
    coords = []
    def z_of(n):
        f = n.get('floor')
        if f is None:
            return 0.0
        return (int(f) - 1) * float(floor_height)
    for nid in path_nodes:
        n = nodes_data[nid]
        coords.append([n['x'], n['y'], z_of(n)])
    feat = {'type': 'Feature', 'properties': {'type': 'route'}, 'geometry': {'type': 'LineString', 'coordinates': coords}}
    gc = {'type': 'FeatureCollection', 'features': [feat]}
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(gc, f, ensure_ascii=False, indent=2)
    return out_path


def save_instructions(instr_list, filepath, title=None):
    if not filepath:
        return
    try:
        now = datetime.datetime.now().isoformat()
        header = f"=== {title or 'Route'} — {now} ===\n"
        with open(filepath, 'a', encoding='utf-8') as f:
            f.write(header)
            for i, line in enumerate(instr_list, 1):
                f.write(f"{i}. {line}\n")
            f.write("\n")
        print('Saved instructions to', filepath)
    except Exception as e:
        print('Failed to save instructions:', e)



def main():
    p = argparse.ArgumentParser()
    p.add_argument('--edges', default='edges.geojson')
    p.add_argument('--stairs', default='stairs.geojson')
    p.add_argument('--rooms', default='rooms.geojson')
    p.add_argument('--floor-height', type=float, default=3.0)
    p.add_argument('--output', default='virtual_layers.geojson')
    p.add_argument('--view', action='store_true', help='Open interactive 3D HTML (requires plotly)')
    p.add_argument('--from-room', default=None)
    p.add_argument('--to-room', default=None)
    p.add_argument('--from-coord', default=None, help='Specify start coordinate as "x,y[,floor]"')
    p.add_argument('--to-coord', default=None, help='Specify target coordinate as "x,y[,floor]"')
    p.add_argument('--random-pair', action='store_true', help='Pick two random points on the network and route between them')
    p.add_argument('--num-random', type=int, default=1, help='Number of random tests to run (when --random-pair)')
    p.add_argument('--random-subroute', action='store_true', help='For computed route: pick two random points on it and route between them')
    p.add_argument('--export-route', default=None, help='If set, save computed route to this GeoJSON file')
    p.add_argument('--instructions-out', default=None, help='Path to save step-by-step instructions (text file)')
    p.add_argument('--interactive', action='store_true', help='Run interactive prompt to pick points and build routes')
    args = p.parse_args()

    print('Loading input files...')
    edges = load_geojson(args.edges)
    stairs = load_geojson(args.stairs)
    try:
        rooms = load_geojson(args.rooms)
    except Exception:
        rooms = {'features': []}

    print('Extracting lines...')
    base_lines = lines_from_edges(edges)
    print(f'Found {len(base_lines)} lines (raw). Splitting at intersections...')
    segs = split_lines_at_intersections(base_lines)
    print(f'Produced {len(segs)} atomic segments.')

    print('Building graph...')
    G, nodes_data = build_graph_from_segments(segs, coord_precision=3)
    print(f'Graph has {len(nodes_data)} nodes and {G.number_of_edges()} edges after horizontal build.')

    print('Adding stairs and vertical connections...')
    G, nodes_data = add_stairs(G, nodes_data, stairs, floor_height=args.floor_height, coord_precision=3)
    print(f'Graph now has {len(nodes_data)} nodes and {G.number_of_edges()} edges total.')

    print('Exporting GeoJSON...')
    out = export_graph_geojson(G, nodes_data, args.output, floor_height=args.floor_height)
    print('Exported:', out)

    # routing tasks
    highlight_path = None

    # Route between room names (existing behavior)
    if args.from_room and args.to_room:
        print('Routing from room', args.from_room, 'to', args.to_room)
        a = find_room_centroid(rooms, args.from_room)
        b = find_room_centroid(rooms, args.to_room)
        if not a or not b:
            print('Could not find room centroids. Check names in rooms.geojson')
        else:
            s_nid, sd = nearest_node(nodes_data, a[0], a[1], floor=a[2])
            t_nid, td = nearest_node(nodes_data, b[0], b[1], floor=b[2])
            print(f'Start nearest node {s_nid} (d={sd:.2f}), end nearest node {t_nid} (d={td:.2f})')
            path = route_between_nodes(G, nodes_data, s_nid, t_nid)
            if path:
                instr = generate_instructions(path, nodes_data, G)
                print('\nTurn-by-turn:')
                for row in instr:
                    print('-', row)
                # save instructions if requested
                if args.instructions_out:
                    save_instructions(instr, args.instructions_out, title=f"Room {args.from_room} -> {args.to_room}")
                highlight_path = path
            else:
                print('No path found between the selected rooms')

    # Route between explicit coordinates
    if args.from_coord and args.to_coord:
        a = parse_coord_str(args.from_coord)
        b = parse_coord_str(args.to_coord)
        if not a or not b:
            print('Invalid --from-coord or --to-coord format. Use x,y[,floor]')
        else:
            print('Routing between coordinates', a, '->', b)
            s_nid, s_created = route_between_coords(G, nodes_data, a[0], a[1], floor=a[2])
            t_nid, t_created = route_between_coords(G, nodes_data, b[0], b[1], floor=b[2])
            if s_nid is None or t_nid is None:
                print('Could not attach to network')
            else:
                path = route_between_nodes(G, nodes_data, s_nid, t_nid)
                if path:
                    instr = generate_instructions(path, nodes_data, G)
                    print('\nTurn-by-turn:')
                    for row in instr:
                        print('-', row)
                    highlight_path = path
                    if args.export_route:
                        export_route_geojson(path, nodes_data, args.export_route, floor_height=args.floor_height)
                    if args.instructions_out:
                        save_instructions(instr, args.instructions_out, title=f"Coords {a} -> {b}")
                else:
                    print('No path found between the specified coordinates')
                # cleanup temporary nodes if not visualizing
                if not args.view:
                    if s_nid is not None and s_created:
                        try:
                            G.remove_node(s_nid)
                        except Exception:
                            pass
                        nodes_data.pop(s_nid, None)
                    if t_nid is not None and t_created:
                        try:
                            G.remove_node(t_nid)
                        except Exception:
                            pass
                        nodes_data.pop(t_nid, None)

    # Random pair tests
    if args.random_pair:
        for i in range(max(1, args.num_random)):
            p1 = pick_random_point_on_network(G, nodes_data)
            p2 = pick_random_point_on_network(G, nodes_data)
            if not p1 or not p2:
                print('Could not pick random points on network')
                continue
            s_nid, s_created = route_between_coords(G, nodes_data, p1['x'], p1['y'], floor=p1.get('floor'))
            t_nid, t_created = route_between_coords(G, nodes_data, p2['x'], p2['y'], floor=p2.get('floor'))
            if s_nid is None or t_nid is None:
                print('Failed to attach random points')
                continue
            path = route_between_nodes(G, nodes_data, s_nid, t_nid)
            if path:
                print(f'Random test {i+1}: route length nodes {len(path)}')
                instr = generate_instructions(path, nodes_data, G)
                for row in instr:
                    print('-', row)
                highlight_path = path
                if args.export_route:
                    base, ext = os.path.splitext(args.export_route)
                    fname = f"{base}_random_{i+1}{ext or '.geojson'}"
                    export_route_geojson(path, nodes_data, fname, floor_height=args.floor_height)
                    print('Exported random route to', fname)
                if args.instructions_out:
                    title = f"Random test {i+1}: ({p1['x']:.3f},{p1['y']:.3f}) -> ({p2['x']:.3f},{p2['y']:.3f})"
                    save_instructions(instr, args.instructions_out, title=title)
            else:
                print('No path found for random test', i+1)
            # cleanup temp nodes
            if s_nid is not None and s_created:
                try:
                    G.remove_node(s_nid)
                except Exception:
                    pass
                nodes_data.pop(s_nid, None)
            if t_nid is not None and t_created:
                try:
                    G.remove_node(t_nid)
                except Exception:
                    pass
                nodes_data.pop(t_nid, None)

    # Random subroute on last computed path
    if args.random_subroute and highlight_path:
        print('Picking two random points on the last route and routing between them')
        rp1 = pick_random_point_on_path(G, nodes_data, highlight_path)
        rp2 = pick_random_point_on_path(G, nodes_data, highlight_path)
        if rp1 and rp2:
            s_nid, s_created = add_temporary_node_on_edge(G, nodes_data, rp1['u'], rp1['v'], rp1['x'], rp1['y'], floor=rp1.get('floor'))
            t_nid, t_created = add_temporary_node_on_edge(G, nodes_data, rp2['u'], rp2['v'], rp2['x'], rp2['y'], floor=rp2.get('floor'))
            path_sub = route_between_nodes(G, nodes_data, s_nid, t_nid)
            if path_sub:
                print('Subroute between random points:')
                instr = generate_instructions(path_sub, nodes_data, G)
                for row in instr:
                    print('-', row)
                if args.export_route:
                    base, ext = os.path.splitext(args.export_route)
                    fname = f"{base}_subroute{ext or '.geojson'}"
                    export_route_geojson(path_sub, nodes_data, fname, floor_height=args.floor_height)
                    print('Exported subroute to', fname)
                if args.instructions_out:
                    save_instructions(instr, args.instructions_out, title='Subroute on last route')
                # if viewing, show last subroute
                highlight_path = path_sub
            # cleanup temp nodes
            if s_created:
                try:
                    G.remove_node(s_nid)
                except Exception:
                    pass
                nodes_data.pop(s_nid, None)
            if t_created:
                try:
                    G.remove_node(t_nid)
                except Exception:
                    pass
                nodes_data.pop(t_nid, None)

    # Final visualization (with optional highlighted route)
    if args.view:
        html = visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True, highlight_path=highlight_path)
        print('3D view written to', html)

    # Interactive mode: allow picking random points and routing during program run
    if args.interactive:
        print('Entering interactive mode. Type "help" for commands.')
        last_path = highlight_path
        session_temp_nodes = set()
        while True:
            try:
                cmd = input('cmd> ').strip()
            except (EOFError, KeyboardInterrupt):
                print('\nExiting interactive mode')
                break
            if not cmd:
                continue
            c = cmd.lower()
            if c in ('exit', 'quit', 'q'):
                break
            if c == 'help':
                print('Commands: help, randompoint, randompair, coords, rooms, subroute, view, exit')
                continue
            if c == 'randompoint':
                pt = pick_random_point_on_network(G, nodes_data)
                if not pt:
                    print('No network points available')
                else:
                    print(f"Random point: {pt['x']:.3f},{pt['y']:.3f} floor={pt.get('floor')}")
                continue
            if c == 'randompair':
                p1 = pick_random_point_on_network(G, nodes_data)
                p2 = pick_random_point_on_network(G, nodes_data)
                if not p1 or not p2:
                    print('Failed to pick random points')
                    continue
                s_nid, s_created = route_between_coords(G, nodes_data, p1['x'], p1['y'], floor=p1.get('floor'))
                t_nid, t_created = route_between_coords(G, nodes_data, p2['x'], p2['y'], floor=p2.get('floor'))
                if s_created:
                    session_temp_nodes.add(s_nid)
                if t_created:
                    session_temp_nodes.add(t_nid)
                if s_nid is None or t_nid is None:
                    print('Attachment to network failed')
                    continue
                path = route_between_nodes(G, nodes_data, s_nid, t_nid)
                if not path:
                    print('No path found')
                    continue
                last_path = path
                instr = generate_instructions(path, nodes_data, G)
                print('Turn-by-turn:')
                for row in instr:
                    print('-', row)
                if args.instructions_out:
                    save_instructions(instr, args.instructions_out, title=f'Interactive randompair {p1["x"]:.3f},{p1["y"]:.3f} -> {p2["x"]:.3f},{p2["y"]:.3f}')
                if args.export_route:
                    base, ext = os.path.splitext(args.export_route)
                    fname = f"{base}_interactive_random{ext or '.geojson'}"
                    export_route_geojson(path, nodes_data, fname, floor_height=args.floor_height)
                    print('Exported route to', fname)
                if args.instructions_out:
                    pass
                if args.view:
                    visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True, highlight_path=path)
                continue
            if c == 'coords':
                try:
                    s = input('Start x,y[,floor]: ').strip()
                    t = input('Target x,y[,floor]: ').strip()
                except (EOFError, KeyboardInterrupt):
                    print('\nCancelled')
                    continue
                a = parse_coord_str(s)
                b = parse_coord_str(t)
                if not a or not b:
                    print('Invalid coordinates')
                    continue
                s_nid, s_created = route_between_coords(G, nodes_data, a[0], a[1], floor=a[2])
                t_nid, t_created = route_between_coords(G, nodes_data, b[0], b[1], floor=b[2])
                if s_created:
                    session_temp_nodes.add(s_nid)
                if t_created:
                    session_temp_nodes.add(t_nid)
                if s_nid is None or t_nid is None:
                    print('Failed to attach to network')
                    continue
                path = route_between_nodes(G, nodes_data, s_nid, t_nid)
                if not path:
                    print('No path found')
                    continue
                last_path = path
                instr = generate_instructions(path, nodes_data, G)
                print('Turn-by-turn:')
                for row in instr:
                    print('-', row)
                if args.instructions_out:
                    save_instructions(instr, args.instructions_out, title=f'Interactive coords {a} -> {b}')
                if args.export_route:
                    fn = args.export_route.replace('.geojson', '_interactive_coords.geojson')
                    export_route_geojson(path, nodes_data, fn, floor_height=args.floor_height)
                    print('Exported route to', fn)
                if args.view:
                    visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True, highlight_path=path)
                continue
            if c == 'rooms':
                try:
                    sname = input('Start room name: ').strip()
                    tname = input('Target room name: ').strip()
                except (EOFError, KeyboardInterrupt):
                    print('\nCancelled')
                    continue
                a = find_room_centroid(rooms, sname)
                b = find_room_centroid(rooms, tname)
                if not a or not b:
                    print('Could not find one of rooms')
                    continue
                s_nid, sd = nearest_node(nodes_data, a[0], a[1], floor=a[2])
                t_nid, td = nearest_node(nodes_data, b[0], b[1], floor=b[2])
                path = route_between_nodes(G, nodes_data, s_nid, t_nid)
                if not path:
                    print('No path found')
                    continue
                last_path = path
                instr = generate_instructions(path, nodes_data, G)
                print('Turn-by-turn:')
                for row in instr:
                    print('-', row)
                if args.instructions_out:
                    save_instructions(instr, args.instructions_out, title=f'Interactive rooms {sname} -> {tname}')
                if args.view:
                    visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True, highlight_path=path)
                continue
            if c == 'subroute':
                if not last_path:
                    print('No last path available')
                    continue
                rp1 = pick_random_point_on_path(G, nodes_data, last_path)
                rp2 = pick_random_point_on_path(G, nodes_data, last_path)
                if not rp1 or not rp2:
                    print('Failed to pick points on path')
                    continue
                s_nid, s_created = add_temporary_node_on_edge(G, nodes_data, rp1['u'], rp1['v'], rp1['x'], rp1['y'], floor=rp1.get('floor'))
                t_nid, t_created = add_temporary_node_on_edge(G, nodes_data, rp2['u'], rp2['v'], rp2['x'], rp2['y'], floor=rp2.get('floor'))
                if s_created:
                    session_temp_nodes.add(s_nid)
                if t_created:
                    session_temp_nodes.add(t_nid)
                path_sub = route_between_nodes(G, nodes_data, s_nid, t_nid)
                if not path_sub:
                    print('No subroute found')
                    continue
                last_path = path_sub
                instr = generate_instructions(path_sub, nodes_data, G)
                print('Turn-by-turn (subroute):')
                for row in instr:
                    print('-', row)
                if args.instructions_out:
                    save_instructions(instr, args.instructions_out, title='Interactive subroute')
                if args.view:
                    visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True, highlight_path=path_sub)
                continue
            if c == 'view':
                if last_path:
                    visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True, highlight_path=last_path)
                    print('3D view written to network_3d.html')
                else:
                    visualize_3d(G, nodes_data, floor_height=args.floor_height, out_html='network_3d.html', show=True)
                    print('3D view written to network_3d.html')
                continue
            print('Unknown command. Type "help" for options.')

        # cleanup session temporary nodes
        for nid in list(session_temp_nodes):
            try:
                if G.has_node(nid):
                    G.remove_node(nid)
            except Exception:
                pass
            nodes_data.pop(nid, None)


if __name__ == '__main__':
    main()
