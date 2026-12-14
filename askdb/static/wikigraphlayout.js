// Positions for the link graph (design wiki more §3.2). Pure: no DOM, the same input gives the same picture.

function neighbours(nodes, edges) {
  const near = new Map(nodes.map((n) => [n.id, new Set()]));
  for (const e of edges) {
    near.get(e.from)?.add(e.to);
    near.get(e.to)?.add(e.from);
  }
  return near;
}

// The centre in the middle, ring 1 around it, ring 2 around that; a node of ring 2 sits near the one it hangs from.
export function radial(nodes, edges) {
  const near = neighbours(nodes, edges), at = new Map(), angle = new Map();
  const rings = [0, 1, 2].map((level) => nodes.filter((n) => (n.level || 0) === level));
  for (const n of rings[0]) at.set(n.id, { x: 0, y: 0 });
  let radius = 0;
  for (const ring of rings.slice(1)) {
    if (!ring.length) continue;
    const parent = (n) => Math.min(Infinity, ...[...near.get(n.id)].filter((id) => angle.has(id)).map((id) => angle.get(id)));
    ring.sort((a, b) => (parent(a) - parent(b)) || a.title.localeCompare(b.title, "ko"));
    radius = Math.max(radius + 150, (ring.length * 46) / (2 * Math.PI));
    const step = (2 * Math.PI) / ring.length;
    ring.forEach((n, i) => {
      const a = -Math.PI / 2 + i * step;
      angle.set(n.id, a);
      at.set(n.id, { x: radius * Math.cos(a), y: radius * Math.sin(a) });
    });
  }
  return at;
}

// Spring layout, run once: a seeded start, a grid for the pushing apart, a fixed number of steps.
export function force(nodes, edges, steps = 200) {
  let seed = 12345;
  const random = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
  const side = 90 * Math.sqrt(nodes.length || 1);
  const points = nodes.map(() => ({ x: (random() - 0.5) * side, y: (random() - 0.5) * side, dx: 0, dy: 0 }));
  const index = new Map(nodes.map((n, i) => [n.id, i]));
  const links = edges.map((e) => [index.get(e.from), index.get(e.to)]).filter(([a, b]) => a !== undefined && b !== undefined);
  const ideal = 90, reach = ideal * 3;
  for (let step = 0; step < steps; step++) {
    const cells = new Map();
    for (const p of points) {
      p.dx = -p.x * 0.01;  // toward the middle, so that unlinked notes stay in view
      p.dy = -p.y * 0.01;
      const key = `${Math.floor(p.x / reach)},${Math.floor(p.y / reach)}`;
      if (!cells.has(key)) cells.set(key, []);
      cells.get(key).push(p);
    }
    for (const p of points) {
      const cx = Math.floor(p.x / reach), cy = Math.floor(p.y / reach);
      for (let i = cx - 1; i <= cx + 1; i++) {
        for (let j = cy - 1; j <= cy + 1; j++) {
          for (const q of cells.get(`${i},${j}`) || []) {
            if (q === p) continue;
            let x = p.x - q.x, y = p.y - q.y, d2 = x * x + y * y;
            if (d2 < 0.01) { x = random() - 0.5; y = random() - 0.5; d2 = 0.5; }
            if (d2 < reach * reach) { p.dx += (x / d2) * ideal * ideal * 0.5; p.dy += (y / d2) * ideal * ideal * 0.5; }
          }
        }
      }
    }
    for (const [a, b] of links) {
      const p = points[a], q = points[b], x = q.x - p.x, y = q.y - p.y;
      const d = Math.hypot(x, y) || 1, pull = ((d - ideal) / d) * 0.25;
      p.dx += x * pull; p.dy += y * pull;
      q.dx -= x * pull; q.dy -= y * pull;
    }
    const most = 40 * (1 - step / steps) + 2;
    for (const p of points) {
      const d = Math.hypot(p.dx, p.dy) || 1, go = Math.min(d, most) / d;
      p.x += p.dx * go; p.y += p.dy * go;
    }
  }
  return new Map(nodes.map((n, i) => [n.id, { x: points[i].x, y: points[i].y }]));
}
