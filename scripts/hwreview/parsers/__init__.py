"""ECAD-specific parsers that write the typed design file (``hwreview.design/1``).

Each parser declares honestly, per capability, what its export carried. A
capability the export lacks is declared absent with a note, and the rules
that need it are then refused (``unsupported``) rather than run on a guess.
"""
