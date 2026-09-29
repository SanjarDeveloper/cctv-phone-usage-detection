// Geometry for drawing danger zones on a camera picture. Points are NORMALISED picture coordinates (0..1, origin top-left),
// exactly what the server stores for a camera-image zone. Pure functions, no DOM: tests/test_zone_geom.py runs them under
// node against the server's own polygon rules (app/zones/model.py), so the editor never offers a shape the server rejects.
export const MAX_POINTS = 32;                 // server: 3..32 points
export const MIN_AREA = 0.0005;               // server: image zone area (fraction of the picture squared)

export const clamp01 = v => Math.min(1, Math.max(0, v));
export const round4 = poly => poly.map(([x, y]) => [Math.round(x * 1e4) / 1e4, Math.round(y * 1e4) / 1e4]);

export function rectPoly(a, b) {
  const x1 = Math.min(a[0], b[0]), x2 = Math.max(a[0], b[0]), y1 = Math.min(a[1], b[1]), y2 = Math.max(a[1], b[1]);
  return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]];
}

export function area(poly) {
  let s = 0;
  for (let i = 0; i < poly.length; i++) { const [x1, y1] = poly[i], [x2, y2] = poly[(i + 1) % poly.length]; s += x1 * y2 - x2 * y1; }
  return Math.abs(s) / 2;
}

const orient = (a, b, c) => { const v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]); return Math.abs(v) < 1e-12 ? 0 : (v > 0 ? 1 : -1); };
export const segmentsCross = (p1, p2, p3, p4) => orient(p1, p2, p3) !== orient(p1, p2, p4) && orient(p3, p4, p1) !== orient(p3, p4, p2);

/** No two non-adjacent edges cross (same rule as app/zones/model.py simple_polygon). */
export function isSimple(poly) {
  const n = poly.length;
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
    if (Math.abs(i - j) === 1 || Math.abs(i - j) === n - 1) continue;
    if (segmentsCross(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n])) return false;
  }
  return true;
}

/** null when the server would accept the shape, otherwise a short reason for the user. */
export function validatePoly(poly) {
  if (!Array.isArray(poly) || poly.length < 3) return 'needs at least 3 points';
  if (poly.length > MAX_POINTS) return `at most ${MAX_POINTS} points`;
  if (!poly.every(p => Number.isFinite(p[0]) && Number.isFinite(p[1]))) return 'invalid coordinates';
  const r = round4(poly);
  if (!r.every(p => p[0] >= 0 && p[0] <= 1 && p[1] >= 0 && p[1] <= 1)) return 'points must stay on the picture';
  if (!isSimple(r)) return 'edges must not cross';
  if (area(r) < MIN_AREA) return 'too small';
  return null;
}

export function pointInPolygon(pt, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function distToSegment(p, a, b) {
  const dx = b[0] - a[0], dy = b[1] - a[1], L = dx * dx + dy * dy;
  const t = L === 0 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L));
  return {d: Math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy)), t};
}

/** Closest edge of a polygon to a point -> {i: edge index (edge i runs from point i to i+1), d, t}. */
export function nearestEdge(poly, p) {
  let best = {i: -1, d: Infinity, t: 0};
  for (let i = 0; i < poly.length; i++) { const r = distToSegment(p, poly[i], poly[(i + 1) % poly.length]); if (r.d < best.d) best = {i, ...r}; }
  return best;
}

/** Ramer-Douglas-Peucker on an open polyline. */
export function rdp(pts, eps) {
  if (pts.length < 3) return pts.slice();
  let idx = -1, dmax = 0;
  for (let i = 1; i < pts.length - 1; i++) { const d = distToSegment(pts[i], pts[0], pts[pts.length - 1]).d; if (d > dmax) { dmax = d; idx = i; } }
  if (dmax <= eps) return [pts[0], pts[pts.length - 1]];
  return rdp(pts.slice(0, idx + 1), eps).slice(0, -1).concat(rdp(pts.slice(idx), eps));
}

/** A freehand stroke -> a polygon of at most MAX_POINTS points (the stroke is closed by joining its ends). */
export function freehandToPolygon(points) {
  let eps = 0.004, poly = rdp(points, eps);
  while (poly.length > MAX_POINTS) { eps *= 1.4; poly = rdp(points, eps); }
  if (poly.length > 3 && Math.hypot(poly[0][0] - poly[poly.length - 1][0], poly[0][1] - poly[poly.length - 1][1]) < 0.004) poly.pop();
  return poly;
}

export const centroid = poly => [poly.reduce((s, p) => s + p[0], 0) / poly.length, poly.reduce((s, p) => s + p[1], 0) / poly.length];
