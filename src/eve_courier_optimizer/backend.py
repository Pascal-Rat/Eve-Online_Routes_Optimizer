"""A portable install omits the extension. Report broken native installs to the caller."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eve_courier_optimizer._native import Gates as Gates
    from eve_courier_optimizer._native import Problem as Problem

engine = None
try:
    import eve_courier_optimizer._native as _native
except ModuleNotFoundError as error:
    if error.name != "eve_courier_optimizer._native":
        raise
else:
    engine = _native
