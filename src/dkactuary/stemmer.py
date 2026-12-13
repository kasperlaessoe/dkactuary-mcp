"""Danish stemmer: the Snowball algorithm (https://snowballstem.org/algorithms/danish/stemmer.html) in plain Python."""
from __future__ import annotations

_VOWELS = set("aeiouyæåø")
_STEP1 = sorted("""hed ethed ered e erede ende erende ene erne ere en heden eren er heder erer heds es endes erendes
enes ernes eres ens hedens erens ers ets erets et eret""".split(), key=len, reverse=True)
_S_ENDING = set("abcdfghjklmnoprtvyzå")
_STEP2 = ("gd", "dt", "gt", "kt")
_STEP3 = sorted(["ig", "lig", "elig", "els", "løst"], key=len, reverse=True)


def _r1(word: str) -> int:
    for i in range(1, len(word)):
        if word[i] not in _VOWELS and word[i - 1] in _VOWELS:
            return max(i + 1, 3)
    return len(word)


def stem(word: str) -> str:
    """Stem one lower-case Danish word."""
    if len(word) < 3:
        return word
    r1 = _r1(word)
    # step 1
    for suf in _STEP1:
        if word.endswith(suf) and len(word) - len(suf) >= r1:
            word = word[: -len(suf)]
            break
    else:
        if word.endswith("s") and len(word) - 1 >= r1 and len(word) >= 2 and word[-2] in _S_ENDING:
            word = word[:-1]

    def step2(w: str) -> str:
        for suf in _STEP2:
            if w.endswith(suf) and len(w) - 2 >= r1:
                return w[:-1]
        return w

    word = step2(word)
    # step 3
    if word.endswith("igst") and len(word) - 4 >= r1:
        word = word[:-2]
    for suf in _STEP3:
        if word.endswith(suf) and len(word) - len(suf) >= r1:
            if suf == "løst":
                word = word[:-1]
            else:
                word = step2(word[: -len(suf)])
            break
    # step 4: undouble
    if len(word) - 2 >= r1 and len(word) >= 2 and word[-1] == word[-2] and word[-1] not in _VOWELS:
        word = word[:-1]
    return word
