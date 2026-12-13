"""Make the pure protocol module importable without Home Assistant installed.

`custom_components.yamaha_tf.rcp` has no HA imports, but importing it through the
package runs `__init__.py`, which does. Put the package directory on the path
instead and import `rcp` as a top-level module.
"""

import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "yamaha_tf"
sys.path.insert(0, str(PKG))
