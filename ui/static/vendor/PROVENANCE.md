# Vendored front-end assets

| asset | version | source | licence | sha256 (tarball / files) |
|---|---|---|---|---|
| three.js (`three-0.170.0/three.module.min.js`) | 0.170.0 | https://registry.npmjs.org/three/-/three-0.170.0.tgz | MIT (`three-0.170.0/LICENSE`) | tarball 4a608a355dcaba72e0e5383cdc814303f5b6060b43c238cdf6932dceb699238d; file 08fd7545d13d2c7f... |
| OrbitControls (`three-0.170.0/addons/OrbitControls.js`) | 0.170.0 | same tarball, `examples/jsm/controls/` | MIT | 80efaadea4f8a636... |
| TransformControls (`three-0.170.0/addons/TransformControls.js`) | 0.170.0 | same tarball, `examples/jsm/controls/` | MIT | 9848ad589dfcf5f3... |

Served locally (no CDN at runtime). Office furniture is procedural geometry authored in `ui/static/js/scene3d.js`
(no third-party 3D models). The default layout (`ui/static/js/office_layout.js`) is an APPROXIMATE reconstruction
from the two camera views, not measured.
