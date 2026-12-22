"""The map of a game: a package's scenes and ways, drawn in the browser while its files change.

``galdr edit <package>`` serves it on this machine alone. The map reads the package's files as
they are written, by a person or by an agent, and never writes to them. What it keeps of its own
is where the boxes stand, in ``.editor/`` inside the package, which the compiler passes over.

- ``reading``: the files, one by one, as scenes and ways, with what is wrong in them.
- ``asking``: what the narrator would read in a turn, from the engine's own composer.
- ``layout``: where the boxes stand.
- ``server``: the page and its data.
"""
