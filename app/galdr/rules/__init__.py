"""Declared state and the effect interpreter: how a game package changes a session.

``store`` keeps a package's declared variables behind one write gate,
``context`` is what rules read and change in a session, and ``effects`` runs
a package's effects. ``play`` is the package's turn mechanics for the
engine: the actions on offer, entry to a scene and the resolution of an
action.
"""
