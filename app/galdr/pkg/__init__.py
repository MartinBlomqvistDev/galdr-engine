"""Game and language packages: the safe YAML loader, the schemas, the compiler and the languages.

A game is data the engine reads, never code. The dramatist writes YAML; the
loader in ``loader.py`` reads it with line marks and a restricted set of
types, ``schemas.py`` holds the Pydantic v2 contract for every file, and
``compiler.py`` resolves the references between files and writes
``build/compiled.json`` with a content hash. The engine plays the compiled
package, never the YAML: ``game.py`` gives each scene a node for the engine
to walk, and ``galdr.rules`` plays the package's rules from it.
``lang.py`` loads the engine's language packages, ``packages/lang/<locale>``,
checks them against the engine's key registry and renders their texts.
"""
