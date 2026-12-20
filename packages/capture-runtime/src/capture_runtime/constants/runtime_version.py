"""The release version of this runtime.

Engine workers never import this module: their archives must stay byte-identical
across releases that do not change them, so the runtime supplies its version to a
worker when the worker needs it (issue #579).
"""

from typing import Final

RUNTIME_VERSION: Final = "0.15.0"
