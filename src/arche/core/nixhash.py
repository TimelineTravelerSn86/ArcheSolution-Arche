"""The two small pieces of Nix's hash format that everything Nix-flavoured shares.

A store path is ``/nix/store/<hash>-<name>``, where the hash is a SHA-256 digest folded to 160
bits (``compress_hash``) and written in Nix's own base-32 (``nix_base32``). The log-file names
of ``arche.logging`` and the sample store paths of Nix Studio are built from the same two
functions, so they live in the kernel, where any module may use them without depending on
another module's implementation (principle P1).
"""

from __future__ import annotations

#: Nix's base-32 alphabet: the digits and the letters without ``e``, ``o``, ``u`` and ``t``, so
#: that a hash can never spell a word.
NIX_ALPHABET = "0123456789abcdfghijklmnpqrsvwxyz"


def nix_base32(data: bytes) -> str:
    """Nix's base32 (no e, o, u, t), most significant character first."""
    length = (len(data) * 8 - 1) // 5 + 1
    chars: list[str] = []
    for n in range(length - 1, -1, -1):
        i, j = divmod(n * 5, 8)
        c = data[i] >> j
        if i < len(data) - 1:
            c |= data[i + 1] << (8 - j)
        chars.append(NIX_ALPHABET[c & 0x1F])
    return "".join(chars)


def compress_hash(digest: bytes, size: int = 20) -> bytes:
    """XOR-fold a digest down to ``size`` bytes, as Nix does for store paths."""
    out = bytearray(size)
    for index, byte in enumerate(digest):
        out[index % size] ^= byte
    return bytes(out)
