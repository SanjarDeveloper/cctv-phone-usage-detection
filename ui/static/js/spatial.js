// World <-> render conversion - the SAME convention as app/spatial/frames.py (tests/test_spatial_js.py checks both).
// World: metres, origin on the floor at the calibration corner, +X / +Y along the two reference walls, +Z up.
// Three.js: right-handed Y-up  ->  render = (x, z, -y).
export const worldToRender = (x, y, z = 0) => [x, z, -y];
export const renderToWorld = (rx, ry, rz) => [rx, -rz, ry];
export function projectH(H, x, y) {          // 3x3 homography (row-major nested arrays)
  const w = H[2][0] * x + H[2][1] * y + H[2][2];
  return [(H[0][0] * x + H[0][1] * y + H[0][2]) / w, (H[1][0] * x + H[1][1] * y + H[1][2]) / w];
}
