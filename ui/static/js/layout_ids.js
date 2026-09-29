// Display numbering of desks and chairs: D1..Dn and C1..Cn. Computed from the layout every time; NEVER stored in it.
// (tests/test_layout_ids.py checks that scripts/twin_annotate.py assigns exactly the same numbers.)
const rad = d => (d || 0) * Math.PI / 180;

/** Metres from a floor point to the footprint of an object (0 inside it). */
export function distToObject(o, x, y) {
  const th = rad(o.rot), dx = x - o.x, dy = y - o.y;
  const lx = dx * Math.cos(th) + dy * Math.sin(th), lz = dx * Math.sin(th) - dy * Math.cos(th);   // inverse of the layout rotation
  return Math.hypot(Math.max(Math.abs(lx) - o.w / 2, 0), Math.max(Math.abs(lz) - o.d / 2, 0));
}

/** Direction a chair faces on the floor (unit vector in world X, Y): its front is local +z. */
export function chairFacing(o) { return [Math.sin(rad(o.rot)), -Math.cos(rad(o.rot))]; }

const alongY = o => Math.abs(Math.sin(rad(o.rot))) > 0.7;               // desk rows: long side along Y

/** -> {desks: {objectId: 'D1'}, chairs: {objectId: {label: 'C1', desk: 'D1' | null}}} */
export function assignIds(objs) {
  const desks = objs.filter(o => o.type === 'desk').sort((a, b) =>
    (Number(alongY(b)) - Number(alongY(a))) || (alongY(a) ? (a.x - b.x || a.y - b.y) : (a.y - b.y || a.x - b.x)));
  const out = {desks: {}, chairs: {}};
  desks.forEach((d, i) => { out.desks[d.id] = 'D' + (i + 1); });
  const owner = new Map();                                              // chair -> nearest desk index (within 2.5 m)
  for (const c of objs.filter(o => o.type === 'chair')) {
    let best = -1, bd = 2.5;
    desks.forEach((d, i) => { const dist = distToObject(d, c.x, c.y); if (dist < bd - 1e-9) { bd = dist; best = i; } });
    owner.set(c.id, best);
  }
  let n = 0;
  const chairs = objs.filter(o => o.type === 'chair');
  const groups = [...desks.keys()].map(i => [i, chairs.filter(c => owner.get(c.id) === i)]).concat([[-1, chairs.filter(c => owner.get(c.id) === -1)]]);
  for (const [i, list] of groups) {
    const row = i >= 0 && alongY(desks[i]);
    list.sort((a, b) => (row || i === -1) ? (a.y - b.y || a.x - b.x) : (a.x - b.x || a.y - b.y));
    for (const c of list) out.chairs[c.id] = {label: 'C' + (++n), desk: i >= 0 ? 'D' + (i + 1) : null};
  }
  return out;
}
