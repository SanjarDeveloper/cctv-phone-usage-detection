// APPROXIMATE default office layout, read off the two camera views (office1 = c302_2k, office2 = cam2_2k) on
// 2026-09-28. NOTHING here is measured: every object has measured:false until corrected in the layout editor with
// tape measurements. Room size comes from the zone set (also unmeasured until entered). World metres (spatial.js).
// Object: {id, type, label, x, y (centre on the floor), w (along x), d (along y), h, rot (degrees about +Z), measured}
export const DEFAULT_LAYOUT_PROVENANCE =
  'Approximate layout traced from the office1/office2 camera stills (2026-09-28); not measured. Procedural furniture ' +
  'authored in this project (no third-party models).';

const o = (id, type, label, x, y, w, d, h, rot = 0) => ({id, type, label, x, y, w, d, h, rot, measured: false});

export const DEFAULT_LAYOUT = [
  // structure
  o('column', 'column', 'Central column', 7.6, 5.2, 0.6, 0.6, 3.0),
  o('door', 'door', 'Entrance door', 11.2, 0.05, 1.0, 0.1, 2.2),
  o('win1', 'window', 'Street windows', 3.0, 7.95, 4.5, 0.1, 1.8),
  o('win2', 'window', 'Street windows', 0.05, 3.5, 0.1, 3.0, 1.8, 90),
  o('sign', 'sign', '"The future is now" wall', 9.6, 0.1, 2.2, 0.1, 1.2),
  // lounge (visible in both cameras) - the initial danger-zone test area
  o('bb1', 'beanbag', 'Beanbag', 9.9, 6.3, 1.0, 1.0, 0.7),
  o('bb2', 'beanbag', 'Beanbag', 10.9, 6.0, 1.0, 1.0, 0.7),
  o('bb3', 'beanbag', 'Beanbag', 10.4, 7.0, 1.0, 1.0, 0.7),
  o('pot1', 'plant', 'Plant (white fluted pot)', 11.4, 7.2, 0.45, 0.45, 1.3),
  o('pot2', 'plant', 'Palm (white fluted pot)', 7.0, 4.6, 0.5, 0.5, 1.8),
  o('tv', 'tv', 'TV on stand', 8.6, 7.7, 1.2, 0.5, 1.6),
  o('wb1', 'whiteboard', 'Wall whiteboard', 9.8, 7.9, 1.4, 0.1, 1.9),
  o('cab', 'cabinet', 'Dark cabinet', 9.2, 7.3, 1.6, 0.5, 0.9),
  // shelving / dividers
  o('shelf1', 'shelf', 'Metal shelving', 6.0, 6.6, 2.4, 0.45, 2.2, 90),
  o('shelf2', 'shelf', 'Metal shelving', 6.0, 4.2, 2.2, 0.45, 2.2, 90),
  o('shelf3', 'shelf', 'Shelving divider', 3.8, 5.3, 3.0, 0.4, 2.3),
  o('wb2', 'whiteboard', 'Mobile whiteboard', 4.2, 4.9, 1.2, 0.5, 1.8),
  o('board', 'sign', 'Worldsense board', 5.6, 3.6, 1.2, 0.1, 1.5),
  // desk rows (office2 foreground) + wall desk + window desk row (office1 background)
  o('d1', 'desk', 'Desk row A', 3.2, 2.2, 3.2, 0.8, 0.75, 35),
  o('d2', 'desk', 'Desk row B', 5.0, 1.6, 3.2, 0.8, 0.75, 35),
  o('d3', 'desk', 'Wall desk', 0.5, 2.2, 0.8, 2.6, 0.75),
  o('d4', 'desk', 'Window desk row', 2.4, 7.2, 3.6, 0.8, 0.75),
  ...[[2.6, 2.8], [3.6, 2.2], [4.4, 2.2], [5.4, 1.2], [6.0, 1.9], [1.1, 1.6], [1.1, 2.8], [1.4, 6.6], [2.4, 6.6], [3.4, 6.6]]
    .map(([x, y], i) => o(`ch${i + 1}`, 'chair', 'Office chair', x, y, 0.55, 0.55, 1.0)),
  o('lap1', 'laptop', 'Laptop', 3.0, 2.1, 0.35, 0.25, 0.02, 35),
  o('lap2', 'laptop', 'Laptop', 4.9, 1.5, 0.35, 0.25, 0.02, 35),
  o('mon1', 'monitor', 'Monitor', 0.4, 1.8, 0.1, 0.6, 0.45, 90),
  o('mon2', 'monitor', 'Monitor', 2.2, 7.4, 0.6, 0.1, 0.45),
  o('pot3', 'plant', 'Plant', 0.4, 0.5, 0.4, 0.4, 1.0),
];
