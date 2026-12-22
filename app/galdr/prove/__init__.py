"""The prover: what holds in every way a game package can be played.

``galdr prove`` walks a package with the real rules and no model. The
exhaustive walker (``walker``) plays every action, walk and unmatched line of
every seat in every state it can reach, with every tier a check can give, and
the random walker (``random_walker``) plays whole evenings under named
personas with seeded dice. ``proofs`` holds what must hold and what was found,
``report`` writes it down, and ``playtest`` runs the package's own tests for
``galdr test``.
"""
