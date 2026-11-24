"""Compatibility alias: the take identity gate lives in the neutral ``studio_face.face_identity`` (the Muse studio
imports it from there; AFP code and tests keep importing it from here). This module IS that module, so patching an
attribute through either name patches the one implementation."""
import sys

from studio_face import face_identity as _impl

sys.modules[__name__] = _impl
