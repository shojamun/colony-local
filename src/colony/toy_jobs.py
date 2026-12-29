"""Toy coding jobs for phase 2. Small, pure functions with exact acceptance tests.

They double as the executor eval: pass rate on these decides which local model writes code.
"""

from __future__ import annotations

from colony.agents import JobSpec

TOY_JOBS: tuple[JobSpec, ...] = (
    JobSpec(
        name="fizzbuzz",
        module="fizzbuzz",
        spec=(
            "def fizzbuzz(n: int) -> list[str]\n"
            "Return the strings for 1..n: 'Fizz' for multiples of 3, 'Buzz' for multiples of 5,\n"
            "'FizzBuzz' for multiples of both, otherwise the number as a string. n <= 0 gives []."
        ),
        tests=(
            "from fizzbuzz import fizzbuzz\n\n"
            "def test_first_fifteen():\n"
            "    assert fizzbuzz(15) == ['1', '2', 'Fizz', '4', 'Buzz', 'Fizz', '7', '8', 'Fizz',\n"
            "                           'Buzz', '11', 'Fizz', '13', '14', 'FizzBuzz']\n\n"
            "def test_empty():\n"
            "    assert fizzbuzz(0) == [] and fizzbuzz(-3) == []\n"
        ),
    ),
    JobSpec(
        name="roman numerals",
        module="roman",
        spec=(
            "def to_roman(n: int) -> str\n"
            "Convert 1 <= n <= 3999 to a Roman numeral using subtractive notation (IV, IX, XL,\n"
            "XC, CD, CM). Raise ValueError for n outside that range."
        ),
        tests=(
            "import pytest\n"
            "from roman import to_roman\n\n"
            "@pytest.mark.parametrize('n,r', [(1, 'I'), (4, 'IV'), (9, 'IX'), (14, 'XIV'),\n"
            "    (40, 'XL'), (90, 'XC'), (400, 'CD'), (1994, 'MCMXCIV'), (3999, 'MMMCMXCIX')])\n"
            "def test_values(n, r):\n"
            "    assert to_roman(n) == r\n\n"
            "@pytest.mark.parametrize('n', [0, -1, 4000])\n"
            "def test_out_of_range(n):\n"
            "    with pytest.raises(ValueError):\n"
            "        to_roman(n)\n"
        ),
    ),
    JobSpec(
        name="balanced brackets",
        module="brackets",
        spec=(
            "def balanced(s: str) -> bool\n"
            "True if every (, [ and { in s is closed by the matching bracket in the right order.\n"
            "Characters other than the six brackets are ignored. The empty string is balanced."
        ),
        tests=(
            "from brackets import balanced\n\n"
            "def test_balanced():\n"
            "    for s in ['', '()', '([]{})', 'a(b[c]{d}e)f', '{[()()]}']:\n"
            "        assert balanced(s), s\n\n"
            "def test_unbalanced():\n"
            "    for s in ['(', ')', '(]', '([)]', '{{}', 'a)b(']:\n"
            "        assert not balanced(s), s\n"
        ),
    ),
    JobSpec(
        name="merge intervals",
        module="intervals",
        spec=(
            "def merge(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]\n"
            "Each interval is (start, end) with start <= end. Merge intervals that overlap or\n"
            "touch (end == next start) and return them sorted by start. Input order is arbitrary;\n"
            "don't modify the input list."
        ),
        tests=(
            "from intervals import merge\n\n"
            "def test_merge():\n"
            "    assert merge([(1, 3), (2, 6), (8, 10), (15, 18)]) == [(1, 6), (8, 10), (15, 18)]\n"
            "    assert merge([(1, 4), (4, 5)]) == [(1, 5)]\n"
            "    assert merge([(5, 7), (1, 2)]) == [(1, 2), (5, 7)]\n"
            "    assert merge([(1, 10), (2, 3)]) == [(1, 10)]\n"
            "    assert merge([]) == []\n\n"
            "def test_input_untouched():\n"
            "    data = [(3, 4), (1, 2)]\n"
            "    merge(data)\n"
            "    assert data == [(3, 4), (1, 2)]\n"
        ),
    ),
    JobSpec(
        name="run-length encoding",
        module="rle",
        spec=(
            "def encode(s: str) -> str\n"
            "def decode(s: str) -> str\n"
            "encode writes each run of the same character as the character followed by the run\n"
            "length, e.g. 'aaabcc' -> 'a3b1c2'. Input to encode never contains digits.\n"
            "decode reverses it; counts can have more than one digit ('a12' -> 12 a's).\n"
            "Empty string maps to empty string both ways."
        ),
        tests=(
            "from rle import decode, encode\n\n"
            "def test_encode():\n"
            "    assert encode('aaabcc') == 'a3b1c2'\n"
            "    assert encode('') == ''\n"
            "    assert encode('x' * 12) == 'x12'\n\n"
            "def test_decode():\n"
            "    assert decode('a3b1c2') == 'aaabcc'\n"
            "    assert decode('z12') == 'z' * 12\n"
            "    assert decode('') == ''\n\n"
            "def test_round_trip():\n"
            "    for s in ['hello', 'aabbbbbbbbbbbbc', ' !! ']:\n"
            "        assert decode(encode(s)) == s\n"
        ),
    ),
    JobSpec(
        name="word frequency",
        module="wordfreq",
        spec=(
            "def top_words(text: str, k: int) -> list[tuple[str, int]]\n"
            "Words are maximal runs of ASCII letters, compared case-insensitively and returned\n"
            "lowercase. Return the k most frequent as (word, count), highest count first, ties\n"
            "broken alphabetically. k <= 0 gives []. Fewer than k distinct words: return them all."
        ),
        tests=(
            "from wordfreq import top_words\n\n"
            "def test_counts_and_order():\n"
            "    text = 'The cat and the hat. THE end, and fin!'\n"
            "    assert top_words(text, 3) == [('the', 3), ('and', 2), ('cat', 1)]\n\n"
            "def test_edges():\n"
            "    assert top_words('a b', 0) == []\n"
            "    assert top_words('b a b', 10) == [('b', 2), ('a', 1)]\n"
            "    assert top_words(\"don't stop\", 5) == [('don', 1), ('stop', 1), ('t', 1)]\n"
        ),
    ),
)
