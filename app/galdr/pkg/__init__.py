"""Game and language packages: the safe YAML loader, the schemas, the compiler and the languages.

A game is data the engine reads, never code. The dramatist writes YAML; the
loader in ``loader.py`` reads it with line marks and a restricted set of
types, ``schemas.py`` holds the Pydantic v2 contract for every file, and
``compiler.py`` resolves the references between files and writes
``build/compiled.json`` with a content hash. The engine will read only the
compiled JSON once it plays packages (step 3.5); it never reads the YAML.
``lang.py`` loads the engine's language packages, ``packages/lang/<locale>``,
checks them against the engine's key registry and renders their texts.
"""
