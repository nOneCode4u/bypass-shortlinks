#!/usr/bin/env python3
"""
obfuscate.py  —  Post-build hardening pass on Bypass_Shortlinks.user.js

The ==UserScript== header is never modified (required by userscript managers).
All passes apply to the body only.

Techniques applied (in order):
  1. Comment strip        remove all // and /* */ comments
  2. Log strip            remove _log() / console.* calls
  3. Symbol mangle        rename internal names to short opaque aliases
  4. String fragmentation split identifiable strings into joined char chunks
                          (seed-based: each build produces different split points)
  5. Char-code encode     encode remaining CSS selectors as charCode arrays
                          decoded via String.fromCharCode — no eval() used
  6. Dead code injection  insert inert code blocks at random positions
  7. Whitespace collapse  remove excess blank lines and trailing spaces

None of these techniques prevent the script from working. They prevent
site owners from grepping for their own selector names, IDs, class names,
or hostnames to find and patch bypass logic.
"""

import functools, sys, re, random, hashlib
from pathlib import Path

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT   = Path(__file__).resolve().parent.parent


def _seed(code):
    h = hashlib.sha256(code.encode()).hexdigest()
    random.seed(int(h[:12], 16))


# ── JS scanning helpers ───────────────────────────────────────────────────────
_REGEX_PREFIX_CHARS = set('([{=,:;!&|?+-*%^~<>')
_LINE_TERMINATORS = '\n\r\u2028\u2029'
# ECMAScript WhiteSpace (including Unicode Space_Separator and BOM).
_JS_WHITESPACE = set(
    ' \t\v\f\u00a0\ufeff\u1680'
    '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a'
    '\u202f\u205f\u3000'
)

def _line_end(s, i):
    """Index of the next JavaScript line terminator at or after i."""
    n = len(s)
    while i < n and s[i] not in _LINE_TERMINATORS:
        i += 1
    return i

def _skip_quoted_back(s, j):
    """Index of the opening quote matching the closing quote at j, or -1."""
    quote = s[j]
    k = j - 1
    while k >= 0:
        if s[k] == quote:
            backslashes = 0
            m = k - 1
            while m >= 0 and s[m] == '\\':
                backslashes += 1
                m -= 1
            if backslashes % 2 == 0:
                return k
        k -= 1
    return -1

def _matching_open_paren(s, close_idx):
    """Index of the '(' matching the ')' at close_idx, or -1."""
    depth = 0
    j = close_idx
    while j >= 0:
        c = s[j]
        if c in ('"', "'"):
            k = _skip_quoted_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '`':
            k = s.rfind('`', 0, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '/' and j > 0 and s[j - 1] == '*':
            k = s.rfind('/*', 0, j - 1)
            j = (k - 1) if k >= 0 else -1
            continue
        if c == '/' and j > 0 and s[j - 1] == '/':
            k = max(s.rfind(ch, 0, j - 1) for ch in _LINE_TERMINATORS)
            j = k if k >= 0 else -1
            continue
        if c == ')':
            depth += 1
        elif c == '(':
            depth -= 1
            if depth == 0:
                return j
        j -= 1
    return -1

def _matching_open_bracket(s, close_idx):
    """Index of the '[' matching the ']' at close_idx, or -1."""
    depth = 0
    j = close_idx
    while j >= 0:
        c = s[j]
        if c in ('"', "'"):
            k = _skip_quoted_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '`':
            k = s.rfind('`', 0, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '/' and j > 0 and s[j - 1] == '*':
            k = s.rfind('/*', 0, j - 1)
            j = (k - 1) if k >= 0 else -1
            continue
        if c == '/' and j > 0 and s[j - 1] == '/':
            k = max(s.rfind(ch, 0, j - 1) for ch in _LINE_TERMINATORS)
            j = k if k >= 0 else -1
            continue
        if c == ']':
            depth += 1
        elif c == '[':
            depth -= 1
            if depth == 0:
                return j
        j -= 1
    return -1

def _closing_paren_is_control(s, close_idx):
    """True when the matching '(' belongs to if/while/for/for await/with (...)."""
    open_idx = _matching_open_paren(s, close_idx)
    if open_idx < 0:
        return False
    start, word = _previous_token(s, open_idx - 1)
    if word == 'await':
        for_start, for_word = _previous_token(s, start)
        if for_word != 'for':
            return False
        before = _skip_ws_back(s, for_start)
        return before < 0 or s[before] != '.'
    if word not in ('if', 'while', 'for', 'with'):
        return False
    before = _skip_ws_back(s, start)
    return before < 0 or s[before] != '.'

def _skip_ws_back(s, j):
    """Skip ECMAScript whitespace, line breaks and block comments backwards."""
    while j >= 0:
        c = s[j]
        if c in _JS_WHITESPACE or c in _LINE_TERMINATORS:
            j -= 1
            continue
        if c == '/' and j > 0 and s[j - 1] == '*':
            start = s.rfind('/*', 0, j - 1)
            if start != -1:
                j = start - 1
                continue
        break
    return j

def _previous_token(s, idx):
    """Return (start_index, token_text) of the token ending at or before idx."""
    j = _skip_ws_back(s, idx)
    if j < 0:
        return -1, ''
    if s[j].isalnum() or s[j] in '_$':
        end = j + 1
        while j >= 0 and (s[j].isalnum() or s[j] in '_$'):
            j -= 1
        return j, s[j + 1:end]
    return j, s[j]

def _regex_open_back(s, close_idx):
    """Index of the opening '/' for a regex ending at close_idx, or -1."""
    k = close_idx - 1
    while k >= 0 and s[k] not in _LINE_TERMINATORS:
        if s[k] == '/':
            backslashes = 0
            m = k - 1
            while m >= 0 and s[m] == '\\':
                backslashes += 1
                m -= 1
            is_comment = k + 1 < len(s) and s[k + 1] in '/*'
            if (backslashes % 2 == 0 and not is_comment
                    and _regex_allowed(s, k)
                    and _skip_regex(s, k) == close_idx + 1):
                return k
        k -= 1
    return -1

def _class_body_is_statement(s, open_idx):
    """True for a class declaration's body, False for a class expression.

    Walks the class heading before the '{' at open_idx, skipping balanced
    groups inside a heritage expression (`extends base()`, `extends mixin(A)`,
    `extends mixins[0]`, `extends a.b`). Returns None when no class heading
    with an `extends` clause ends at that brace.
    """
    tokens = []
    j = _skip_ws_back(s, open_idx - 1)
    while j >= 0 and len(tokens) < 64:
        c = s[j]
        if c == ')':
            k = _matching_open_paren(s, j)
            if k < 0:
                return None
            tokens.append('()')
            j = _skip_ws_back(s, k - 1)
            continue
        if c == ']':
            k = _matching_open_bracket(s, j)
            if k < 0:
                return None
            tokens.append('[]')
            j = _skip_ws_back(s, k - 1)
            continue
        start, word = _previous_token(s, j)
        if not word:
            return None
        tokens.append(word)
        if word in (';', '{', '}'):
            # A completed statement or block ends the heading: never reuse an
            # `extends` clause that belongs to an earlier statement.
            break
        if word[0].isalnum() or word[0] in '_$':
            j = _skip_ws_back(s, start)
        else:
            j = _skip_ws_back(s, j - 1)
        if len(tokens) > 1 and tokens[-2] == 'class':
            # One token before `class` decides declaration vs expression.
            tokens.append(_previous_token(s, j)[1] if j >= 0 else '')
            break
    if 'extends' not in tokens:
        return None
    rest = tokens[tokens.index('extends') + 1:]
    if rest and rest[0] == 'class':
        after_class = rest[1:]
    elif rest and (rest[0][0].isalnum() or rest[0][0] in '_$') and len(rest) > 1 and rest[1] == 'class':
        after_class = rest[2:]
    else:
        return None
    prefix = after_class[0] if after_class else ''
    return prefix in ('', ';', '{', '}', 'export', 'default')

def _matching_open_brace(s, close_idx):
    depth = 0
    j = close_idx
    while j >= 0:
        c = s[j]
        if c in ('"', "'", '`'):
            k = _skip_quoted_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '/':
            k = _regex_open_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '}':
            depth += 1
        elif c == '{':
            depth -= 1
            if depth == 0:
                return j
        j -= 1
    return -1

def _closing_brace_is_arrow_body(s, close_idx):
    """True when '}' at close_idx ends the body of an arrow function."""
    open_idx = _matching_open_brace(s, close_idx)
    if open_idx < 0:
        return False
    j = _skip_ws_back(s, open_idx - 1)
    return j > 0 and s[j] == '>' and s[j - 1] == '='

def _open_brace_is_block(s, open_idx):
    """True when the '{' at open_idx starts a statement block, not an object."""
    j = _skip_ws_back(s, open_idx - 1)
    if j < 0:
        return True
    c = s[j]
    if c in ';{})':
        return True
    if c == ']':
        return _class_body_is_statement(s, open_idx) is True
    if c == '>':
        return j > 0 and s[j - 1] == '='
    if c.isalnum() or c in '_$':
        k, word = _previous_token(s, j)
        if word in ('else', 'try', 'finally', 'do', 'static'):
            return True
        before_keyword, previous_word = _previous_token(s, k - 1)
        if previous_word in ('class', 'interface', 'enum', 'namespace'):
            _, prefix = _previous_token(s, before_keyword - 1)
            return prefix in ('', ';', '{', '}', 'export', 'default')
        return False
    return False


def _colon_starts_statement(s, colon_idx):
    """True when ':' at colon_idx ends a case/default clause or a statement label."""
    j = _skip_ws_back(s, colon_idx - 1)
    if j < 0:
        return False
    start, word = _previous_token(s, j)
    # Case/default clause: scan the clause head at bracket depth 0.
    k = j
    depth_paren = 0
    depth_bracket = 0
    while k >= 0:
        c = s[k]
        if c == ')':
            depth_paren += 1
        elif c == '(':
            if depth_paren == 0:
                break
            depth_paren -= 1
        elif c == ']':
            depth_bracket += 1
        elif c == '[':
            if depth_bracket == 0:
                break
            depth_bracket -= 1
        elif depth_paren == 0 and depth_bracket == 0:
            if c in ';{}':
                break
            if c.isalnum() or c in '_$':
                ts, tw = _previous_token(s, k)
                if tw in ('case', 'default'):
                    pk = _skip_ws_back(s, ts)
                    if pk < 0:
                        return True
                    p = s[pk]
                    if p in ';}:':
                        return True
                    if p == '{':
                        return _open_brace_is_block(s, pk)
                    if p == ')' and _closing_paren_is_control(s, pk):
                        return True
                    break
                k = ts
                continue
        k -= 1
    # Statement label at the start of a statement.
    if word and (word[0].isalnum() or word[0] in '_$'):
        pk = _skip_ws_back(s, start)
        if pk < 0:
            return True
        c = s[pk]
        if c in ';}':
            return True
        if c == ':':
            return _colon_starts_statement(s, pk)
        if c == '{':
            return _open_brace_is_block(s, pk)
    return False


def _closing_brace_is_block(s, close_idx):
    """True when '}' at close_idx ends a statement block, not an object literal."""
    open_idx = _matching_open_brace(s, close_idx)
    if open_idx < 0:
        return False
    j = _skip_ws_back(s, open_idx - 1)
    if j < 0:
        return True
    c = s[j]
    if c in ';{}':
        return True
    if c == ')':
        # Covers if/while/for/switch/catch conditions, function declarations
        # and class/object method bodies. Function expressions end an
        # expression, so a following '/' starts division, not a regex.
        open_paren = _matching_open_paren(s, j)
        if open_paren < 0:
            return True
        before_paren, word = _previous_token(s, open_paren - 1)
        if word == 'function':
            return False
        if word not in ('if', 'while', 'for', 'with', 'switch', 'catch'):
            before_name, name_word = _previous_token(s, open_paren - 1)
            if name_word and name_word not in ('if', 'while', 'for', 'with', 'switch', 'catch'):
                before_function, function_word = _previous_token(s, before_name)
                if function_word == '*':
                    before_star, star_word = _previous_token(s, before_function - 1)
                    if star_word == 'function':
                        before_function, function_word = before_star, star_word
                if function_word == 'function':
                    before_function_word = ''
                    if before_function >= 0:
                        before_async, before_function_word = _previous_token(s, before_function)
                        if before_function_word == 'async':
                            # Check what precedes async in `x = async function f() {}`.
                            _, before_function_word = _previous_token(s, before_async)
                    return before_function_word in ('', ';', '{', '}')
        # A class heading may end in a call (`extends base()`) or an index
        # (`extends mixins[0]`), not just a name. A class declaration ends a
        # statement; a class expression can be followed by a division.
        if c in ')]':
            class_statement = _class_body_is_statement(s, open_idx)
            if class_statement is not None:
                return class_statement
        return True
    if c == ']':
        class_statement = _class_body_is_statement(s, open_idx)
        if class_statement is not None:
            return class_statement
        return False
    if c == ':':
        return _colon_starts_statement(s, j)
    if c == '>':
        # An arrow function body is an expression, not a statement block.
        if j > 0 and s[j - 1] == '=':
            return False
    if c.isalnum() or c in '_$':
        k, word = _previous_token(s, j)
        if word in ('else', 'try', 'finally', 'do', 'static'):
            return True
        before_keyword, previous_word = _previous_token(s, k - 1)
        if previous_word in ('class', 'interface', 'enum', 'namespace'):
            _, prefix = _previous_token(s, before_keyword - 1)
            return prefix in ('', ';', '{', '}', 'export', 'default')
        if previous_word in ('extends', '.'):
            cursor = before_keyword if previous_word == 'extends' else before_keyword - 1
            while cursor >= 0:
                prev_idx, token = _previous_token(s, cursor)
                if token == 'class':
                    _, prefix = _previous_token(s, prev_idx - 1)
                    return prefix in ('', ';', '{', '}', 'export', 'default')
                if not token:
                    return False
                if token in ('extends', '.'):
                    cursor = prev_idx - 1
                    continue
                if token[0].isalnum() or token[0] in '_$':
                    cursor = prev_idx
                    continue
                return False
        return False
    return False
_REGEX_PREFIX_WORDS = {
    'return', 'typeof', 'case', 'delete', 'void', 'throw', 'in',
    'instanceof', 'new', 'do', 'else', 'yield', 'await',
}

def _inside_for_head(s, idx):
    """True when idx is inside the (...) condition/head of a for statement."""
    depth = 0
    j = idx
    while j >= 0:
        c = s[j]
        if c in ('"', "'"):
            k = _skip_quoted_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '`':
            k = s.rfind('`', 0, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '/' and j > 0 and s[j - 1] == '*':
            k = s.rfind('/*', 0, j - 1)
            j = (k - 1) if k >= 0 else -1
            continue
        if c == '/' and j > 0 and s[j - 1] == '/':
            k = max(s.rfind(ch, 0, j - 1) for ch in _LINE_TERMINATORS)
            j = k if k >= 0 else -1
            continue
        if c == ')':
            depth += 1
        elif c == '(':
            if depth == 0:
                start, word = _previous_token(s, j - 1)
                if word == 'await':
                    for_start, for_word = _previous_token(s, start)
                    if for_word == 'for':
                        before = _skip_ws_back(s, for_start)
                        return before < 0 or s[before] != '.'
                    return False
                if word != 'for':
                    return False
                before = _skip_ws_back(s, start)
                return before < 0 or s[before] != '.'
            depth -= 1
        j -= 1
    return False

def _enclosing_for_open(s, idx):
    """Index of the '(' of the enclosing for/for-await head, or -1.

    idx must be at the head's top level, not inside a nested ()/[]/{} group.
    """
    depth = 0
    j = idx
    while j >= 0:
        c = s[j]
        if c in ('"', "'"):
            k = _skip_quoted_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '`':
            k = s.rfind('`', 0, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '/' and j > 0 and s[j - 1] == '*':
            k = s.rfind('/*', 0, j - 1)
            j = (k - 1) if k >= 0 else -1
            continue
        if c == '/' and j > 0 and s[j - 1] == '/':
            k = max(s.rfind(ch, 0, j - 1) for ch in _LINE_TERMINATORS)
            j = k if k >= 0 else -1
            continue
        if c in ')]}':
            depth += 1
        elif c in '([{':
            if c == '(' and depth == 0:
                start, word = _previous_token(s, j - 1)
                if word == 'await':
                    for_start, for_word = _previous_token(s, start)
                    if for_word == 'for':
                        before = _skip_ws_back(s, for_start)
                        if before < 0 or s[before] != '.':
                            return j
                    return -1
                if word == 'for':
                    before = _skip_ws_back(s, start)
                    if before < 0 or s[before] != '.':
                        return j
                return -1
            if depth == 0:
                return -1
            depth -= 1
        j -= 1
    return -1

def _for_header_has_semicolon(s, open_idx):
    """True when a for(...) head contains a top-level ';' (a C-style for)."""
    depth = 0
    i = open_idx + 1
    n = len(s)
    while i < n:
        c = s[i]
        if c in ('"', "'"):
            i = _skip_string(s, i, c)
            continue
        if c == '`':
            i = _skip_template(s, i)
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '/':
            j = _line_end(s, i)
            i = n if j == -1 else j
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '*':
            j = s.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == '/' and _regex_allowed(s, i, in_for_header=True):
            i = _skip_regex(s, i)
            continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if c == ')' and depth == 0:
                return False
            depth -= 1
        elif c == ';' and depth == 0:
            return True
        i += 1
    return False

def _for_of_separator(s, of_start):
    """True when the 'of' at of_start is the separator of a for-of head."""
    open_idx = _enclosing_for_open(s, of_start)
    if open_idx < 0 or _for_header_has_semicolon(s, open_idx):
        return False
    prev = _skip_ws_back(s, of_start - 1)
    if prev < 0 or s[prev] == '.':
        return False
    if not (s[prev].isalnum() or s[prev] in '_$]}'):
        return False
    start, word = _previous_token(s, prev)
    if word in ('let', 'const', 'var'):
        return False
    i = of_start + 2
    while i < len(s) and (s[i] in _JS_WHITESPACE or s[i] in _LINE_TERMINATORS):
        i += 1
    if i < len(s) and s[i] in '=.:':
        return False
    return True

def _skip_string(s, i, quote):
    i += 1
    while i < len(s):
        c = s[i]
        if c == '\\':
            i += 2
            continue
        if c == quote:
            return i + 1
        i += 1
    return i

def _skip_template(s, i):
    i += 1
    while i < len(s):
        c = s[i]
        if c == '\\':
            i += 2
            continue
        if c == '`':
            return i + 1
        if c == '$' and i + 1 < len(s) and s[i + 1] == '{':
            i = _skip_template_expr(s, i + 2)
            continue
        i += 1
    return i

def _skip_template_expr(s, i):
    """Skip a ${...} interpolation, including nested templates and strings."""
    depth = 1
    n = len(s)
    while i < n:
        c = s[i]
        if c in ('"', "'"):
            i = _skip_string(s, i, c)
            continue
        if c == '`':
            i = _skip_template(s, i)
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '/':
            j = _line_end(s, i)
            i = n if j == -1 else j
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '*':
            j = s.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == '/' and _regex_allowed(s, i):
            i = _skip_regex(s, i)
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i

def _slash_closes_regex(s, j):
    """True when the slash at j closes a regex literal rather than dividing.

    Walks back over the regex body to its opening slash, which must itself be in
    a regex-allowed position. If the slash at j is a terminator, a slash after
    it is a division operator, not the start of another regex.
    """
    i = j - 1
    if i < 0 or s[i] in _LINE_TERMINATORS:
        return False
    in_class = False
    while i >= 0:
        c = s[i]
        if c in _LINE_TERMINATORS:
            return False
        if c in '/[]':
            backslashes = 0
            m = i - 1
            while m >= 0 and s[m] == '\\':
                backslashes += 1
                m -= 1
            if backslashes % 2 == 1:
                i -= 1
                continue
            if c == ']':
                in_class = True
            elif c == '[' and in_class:
                in_class = False
            elif c == '/' and not in_class:
                return _regex_allowed(s, i)
        i -= 1
    return False


def _regex_allowed(s, i, in_for_header=False):
    j = _skip_ws_back(s, i - 1)
    if j < 0:
        return True
    if s[j] in '+-' and j > 0 and s[j - 1] == s[j]:
        # `x++ / 2` is a postfix update followed by division; `++/re/` at the
        # start of an expression is a prefix update whose operand is a regex.
        p = _skip_ws_back(s, j - 2)
        return not (p >= 0 and (s[p].isalnum() or s[p] in '_$)]}"\'`'))
    if s[j] in _REGEX_PREFIX_CHARS:
        return True
    if s[j] == '.' and j >= 2 and s[j - 1] == '.' and s[j - 2] == '.':
        # A regex can be the operand of a spread: [.../re/.exec(text)].
        return True
    if s[j] == '/':
        # A slash right after a regex literal's closing slash is division:
        # `/a/ / 2` must not treat the second slash as a regex opener.
        if _slash_closes_regex(s, j):
            return False
        # A slash that follows an expression is a division operator, so a
        # regex literal can be its right-hand operand.
        p = _skip_ws_back(s, j - 1)
        if p < 0 or s[p].isalnum() or s[p] in '_$)]}"\'`':
            return True
        return False
    if s[j] == ')' and _closing_paren_is_control(s, j):
        return True
    if s[j] == '}':
        if _closing_brace_is_block(s, j):
            return True
        # A line break after an arrow function body inserts a semicolon (the
        # body cannot be divided), so a slash on a later line opens a regex.
        return (any(ch in _LINE_TERMINATORS for ch in s[j + 1:i])
                and _closing_brace_is_arrow_body(s, j))
    k = j
    while k >= 0 and (s[k].isalnum() or s[k] in '_$'):
        k -= 1
    word = s[k + 1:j + 1]
    if word == 'of':
        if in_for_header:
            return True
        return _for_of_separator(s, k + 1)
    if word in _REGEX_PREFIX_WORDS:
        p = _skip_ws_back(s, k)
        if p >= 0 and s[p] == '.':
            return False
        if word in ('await', 'yield') and not _contextual_regex_prefix(s, k, word):
            return False
        return True
    if word in ('break', 'continue', 'debugger'):
        # A line break after these statements inserts a semicolon (ASI), so a
        # slash on the next line starts a regex statement, not a division.
        p = _skip_ws_back(s, k)
        if p >= 0 and s[p] == '.':
            return False
        return any(ch in _LINE_TERMINATORS for ch in s[j + 1:i])
    return False

def _function_header_kind(s, open_idx):
    """Return async/generator/sync for the function whose '{' is at open_idx.

    Return None when the brace starts a plain block (if/for/try/object/class).
    """
    j = _skip_ws_back(s, open_idx - 1)
    if j < 0:
        return None
    # Arrow function body: (...) => {, x => { or async x => {
    if s[j] == '>' and j > 0 and s[j - 1] == '=':
        p = _skip_ws_back(s, j - 2)
        if p >= 0 and s[p] == ')':
            op = _matching_open_paren(s, p)
            before = _skip_ws_back(s, op - 1) if op >= 0 else -1
            if before >= 0:
                _, word = _previous_token(s, before)
                if word == 'async':
                    return 'async'
        elif p >= 0:
            # A single unparenthesized parameter: async x => { ... }
            start, param = _previous_token(s, p)
            if param:
                before = _skip_ws_back(s, start)
                if before >= 0:
                    _, word = _previous_token(s, before)
                    if word == 'async' and not any(
                            ch in _LINE_TERMINATORS for ch in s[before + 1:start + 1]):
                        return 'async'
        return 'sync'
    if s[j] == ')':
        op = _matching_open_paren(s, j)
        if op < 0:
            return None
        before_op, word = _previous_token(s, op - 1)
        if word == 'await' and _previous_token(s, before_op)[1] == 'for':
            # `for await (...)` loop body is a control block, not a function.
            return None
        if word in ('if', 'while', 'for', 'with', 'switch', 'catch'):
            # A keyword may also be a method name, e.g. `async if() {}` or
            # `*while() {}`. Only a bare keyword is a control header.
            _, modifier = _previous_token(s, before_op)
            if modifier not in ('async', '*', 'static', 'get', 'set'):
                return None
        # Quoted method name: [async] [*] 'name'(...)
        if word in ("'", '"'):
            open_quote = _skip_quoted_back(s, before_op)
            if open_quote >= 0:
                prev_start, prev_word = _previous_token(s, open_quote - 1)
                if prev_word == '*':
                    _, prev2 = _previous_token(s, prev_start - 1)
                    return 'async_generator' if prev2 == 'async' else 'generator'
                if prev_word == 'async':
                    return 'async'
                return 'sync'
        # Computed method name: [async] [*] [expr](...)
        if word == ']':
            open_bracket = _matching_open_bracket(s, before_op)
            if open_bracket >= 0:
                before_mod, mod = _previous_token(s, open_bracket - 1)
                if mod == '*':
                    _, prefix = _previous_token(s, before_mod - 1)
                    return 'async_generator' if prefix == 'async' else 'generator'
                if mod == 'async':
                    return 'async'
                return 'sync'
        # Function declaration/expression: [async] function [*] [name] (...
        name_start, name = before_op, word
        if name and name not in ('function', '*'):
            if before_op >= 0 and s[before_op] == '#':
                # Private method: [async] [*] #name(...).  Skip the complete
                # private name before looking for an `async` or `*` modifier.
                name_start = before_op
                before_name, prev = _previous_token(s, before_op - 1)
            else:
                before_name, prev = _previous_token(s, before_op)
        else:
            before_name, prev = before_op, word
        is_async = False
        is_gen = (prev == '*') or (name == '*')
        scan_idx = before_name
        if prev == '*':
            scan_idx, prev2 = _previous_token(s, before_name - 1)
            if prev2 == 'function':
                scan_idx, prev3 = _previous_token(s, scan_idx - 1)
                is_async = (prev3 == 'async')
                return 'async_generator' if is_async else 'generator'
        if prev == 'function':
            scan_idx2, prev2 = _previous_token(s, before_name - 1)
            is_async = (prev2 == 'async')
            return ('async_generator' if is_async else 'generator') if is_gen else ('async' if is_async else 'sync')
        # Method: [async] [*] name(...
        if is_gen:
            prev_idx, prev_word = _previous_token(s, before_name - 1)
            is_async = (prev_word == 'async')
            return 'async_generator' if is_async else 'generator'
        if prev == 'async':
            return 'async'
        # Any other ')' before '{' (e.g. foo() {) is a method, or a block
        # after a call in an expression; treat a plain method as sync.
        if name and name not in ('else', 'try', 'finally', 'do'):
            return 'sync'
        return None
    return None


def _arrow_header_kind(s, eq_idx):
    """Return async or sync for the arrow whose '=>' starts at eq_idx."""
    p = _skip_ws_back(s, eq_idx - 1)
    if p >= 0 and s[p] == ')':
        op = _matching_open_paren(s, p)
        before = _skip_ws_back(s, op - 1) if op >= 0 else -1
        if before >= 0:
            _, word = _previous_token(s, before)
            if word == 'async':
                return 'async'
    elif p >= 0:
        start, param = _previous_token(s, p)
        if param:
            before = _skip_ws_back(s, start)
            if before >= 0:
                _, word = _previous_token(s, before)
                if word == 'async' and not any(
                        ch in _LINE_TERMINATORS for ch in s[before + 1:start + 1]):
                    return 'async'
    return 'sync'


def _concise_arrow_body_reaches(s, eq_idx, idx):
    """True when the concise arrow body starting after '=>' includes idx."""
    i = eq_idx + 2
    depth = 0
    last_sig = ''
    while i < idx:
        c = s[i]
        if c in _LINE_TERMINATORS:
            if depth == 0 and last_sig and (
                    last_sig.isalnum() or last_sig in '_$)]}`"\''):
                k = i + 1
                while k < idx and (s[k] in _JS_WHITESPACE or s[k] in _LINE_TERMINATORS):
                    k += 1
                if k < idx:
                    # A line break only inserts a semicolon when the next token
                    # cannot continue this expression (e.g. `&&`, `+`, `(`).
                    if s[k] in '.([`+-*/%&|^<>=?:':
                        i += 1
                        continue
                    if s.startswith('in', k) and (
                            k + 2 >= len(s) or not (s[k + 2].isalnum() or s[k + 2] in '_$')):
                        i += 1
                        continue
                    if s.startswith('instanceof', k) and (
                            k + 10 >= len(s) or not (s[k + 10].isalnum() or s[k + 10] in '_$')):
                        i += 1
                        continue
                    return False
            i += 1
            continue
        if c in ('"', "'"):
            i = _skip_string(s, i, c)
            last_sig = c
            continue
        if c == '`':
            i = _skip_template(s, i)
            last_sig = '`'
            continue
        if c == '/' and i + 1 < len(s) and s[i + 1] == '/':
            j = _line_end(s, i)
            i = len(s) if j == -1 else j
            continue
        if c == '/' and i + 1 < len(s) and s[i + 1] == '*':
            j = s.find('*/', i + 2)
            i = len(s) if j == -1 else j + 2
            continue
        if c == '/' and _regex_allowed(s, i):
            i = _skip_regex(s, i)
            last_sig = '/'
            continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                return False
            depth -= 1
        elif c in ';,' and depth == 0:
            return False
        if not c.isspace():
            last_sig = c
        i += 1
    return True


@functools.lru_cache(maxsize=8192)
def _enclosing_function_kind(s, idx):
    """Nearest enclosing function kind at idx, or None at top level."""
    j = idx - 1
    skip_arrow_header = False
    while j >= 0:
        c = s[j]
        if c in ('"', "'"):
            k = _skip_quoted_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '`':
            k = s.rfind('`', 0, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '/':
            k = _regex_open_back(s, j)
            if k >= 0:
                j = k - 1
                continue
        if c == '>':
            if j > 0 and s[j - 1] == '=':
                if skip_arrow_header:
                    skip_arrow_header = False
                elif _concise_arrow_body_reaches(s, j - 1, idx):
                    return _arrow_header_kind(s, j - 1)
                j -= 2
                continue
            j -= 1
            continue
        if c == '}':
            k = _matching_open_brace(s, j)
            if k >= 0:
                if _closing_brace_is_arrow_body(s, j):
                    skip_arrow_header = True
                j = k - 1
                continue
        if c == '{':
            kind = _function_header_kind(s, j)
            if kind:
                return kind
            j -= 1
            continue
        j -= 1
    return None


def _contextual_regex_prefix(s, k, word):
    """True when await/yield is an operator at this use site.

    await is an operator inside async functions and at module top level; yield
    inside generators. A declaration elsewhere in the file does not turn an
    operator inside a nested function into an identifier.
    """
    kind = _enclosing_function_kind(s, k)
    if word == 'await':
        if kind in ('async', 'async_generator'):
            return True
        if kind is None:
            if re.search(r'(?m)^\s*(?:import|export)\b', s):
                return True
        return False
    if kind in ('generator', 'async_generator'):
        return True
    return False

def _skip_regex(s, i):
    i += 1
    in_class = False
    while i < len(s):
        c = s[i]
        if c == '\\':
            i += 2
            continue
        if c == '[':
            in_class = True
        elif c == ']':
            in_class = False
        elif c == '/' and not in_class:
            return i + 1
        elif c in _LINE_TERMINATORS:
            return i
        i += 1
    return i


# ── 1. Strip comments ─────────────────────────────────────────────────────────
def strip_comments(body):
    out = []
    i = 0
    n = len(body)
    while i < n:
        c = body[i]
        if c in ('"', "'"):
            j = _skip_string(body, i, c)
            out.append(body[i:j])
            i = j
            continue
        if c == '`':
            j = _skip_template(body, i)
            out.append(body[i:j])
            i = j
            continue
        if c == '/' and i + 1 < n and body[i + 1] == '/':
            j = _line_end(body, i)
            i = n if j == -1 else j
            continue
        if c == '/' and i + 1 < n and body[i + 1] == '*':
            j = body.find('*/', i + 2)
            block = body[i:] if j == -1 else body[i:j + 2]
            out.append('\n' * block.count('\n'))
            i = n if j == -1 else j + 2
            continue
        if c == '/' and _regex_allowed(body, i):
            j = _skip_regex(body, i)
            out.append(body[i:j])
            i = j
            continue
        out.append(c)
        i += 1
    return ''.join(out)


# ── 2. Strip log calls ────────────────────────────────────────────────────────
def _match_paren(s, open_idx):
    depth = 0
    i = open_idx
    n = len(s)
    while i < n:
        c = s[i]
        if c in ('"', "'"):
            i = _skip_string(s, i, c)
            continue
        if c == '`':
            i = _skip_template(s, i)
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '/':
            j = _line_end(s, i)
            i = n if j == -1 else j
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '*':
            j = s.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == '/' and _regex_allowed(s, i):
            i = _skip_regex(s, i)
            continue
        if c == '(':
            depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


_OPERAND_KEYWORDS = frozenset((
    'typeof', 'void', 'delete', 'new', 'in', 'instanceof', 'await', 'yield', 'case', 'else', 'do',
))


def _needs_asi_guard(s, idx):
    """True when a replacement at idx could join the previous line's expression."""
    j = idx - 1
    saw_newline = False
    while j >= 0 and (s[j] in _JS_WHITESPACE or s[j] in _LINE_TERMINATORS):
        if s[j] in _LINE_TERMINATORS:
            saw_newline = True
        j -= 1
    if not saw_newline or j < 0:
        return False
    if s[j] == ')' and _closing_paren_is_control(s, j):
        return False
    if s[j] == '}':
        # A statement block ends itself, but a closing brace that ends an
        # expression (object/class/function initializer or arrow body) needs
        # the guard so the next line cannot be called as one.
        return not _closing_brace_is_block(s, j)
    if s[j].isalnum() or s[j] in '_$':
        # A keyword that takes an operand continues onto the next line.
        start, word = _previous_token(s, j)
        if word in _OPERAND_KEYWORDS:
            # `obj.new` or `obj.delete` is a property name, not an operator.
            before = _skip_ws_back(s, start)
            if before < 0 or s[before] != '.':
                return False
    if s[j] == '/':
        # A regex literal closes an expression (needs the guard); a slash that
        # is a division operator continues the expression (no guard).
        return _slash_closes_regex(s, j)
    return s[j] not in ';{}([,:=?&|+-*/%<>!~^'


def strip_logs(body):
    out = []
    i = 0
    n = len(body)
    while i < n:
        c = body[i]
        if c in ('"', "'"):
            j = _skip_string(body, i, c)
            out.append(body[i:j])
            i = j
            continue
        if c == '`':
            j = _skip_template(body, i)
            out.append(body[i:j])
            i = j
            continue
        if (c == '/' and i + 1 < n and body[i + 1] == '/') or body.startswith('<!--', i):
            # `//` and the classic-script HTML-like `<!--` both comment out the rest of the line.
            j = _line_end(body, i)
            j = n if j == -1 else j
            out.append(body[i:j])
            i = j
            continue
        if c == '/' and i + 1 < n and body[i + 1] == '*':
            j = body.find('*/', i + 2)
            j = n if j == -1 else j + 2
            out.append(body[i:j])
            i = j
            continue
        if c == '/' and _regex_allowed(body, i):
            j = _skip_regex(body, i)
            out.append(body[i:j])
            i = j
            continue
        prev = body[i - 1] if i else ''
        boundary = not (prev.isalnum() or prev in '_$')
        prev_sig_idx = _skip_ws_back(body, i - 1)
        prev_sig = body[prev_sig_idx] if prev_sig_idx >= 0 else ''
        matched = None
        if boundary and prev_sig != '.' and body.startswith('console', i):
            m = re.match(r'console\s*\.\s*(?:log|warn|error|info)\s*\(', body[i:])
            if m:
                matched = _match_paren(body, i + m.end() - 1)
        elif (boundary and prev_sig != '.') and body.startswith('_log', i):
            m = re.match(r'_log\s*\(', body[i:])
            if m and not re.search(r'function\s+$', body[max(0, i - 20):i]):
                end = _match_paren(body, i + m.end() - 1)
                k = end
                while k < len(body) and body[k] in ' \t\r\n':
                    k += 1
                if not (k < len(body) and body[k] == '{'):
                    matched = end
        if matched is not None:
            out.append((';' if _needs_asi_guard(body, i) else '') + '(void 0)')
            i = matched
            continue
        out.append(c)
        i += 1
    return ''.join(out)


# ── 3. Symbol mangling ────────────────────────────────────────────────────────
SYMBOLS = {
    '_SETTINGS':         '_p0',
    '_BTN':              '_p1',
    '_NET':              '_p2',
    '_AAB':              '_p3',
    '_CNTDN':            '_p4',
    '_CAPTCHA':          '_p5',
    '_BAPI':             '_p6',
    '_cfg':              '_p7',
    '_HOST':             '_p8',
    '_URL':              '_p9',
    '_PATH':             '_pa',
    '_uw':               '_pb',
    'PROCEED_WORDS':     '_pc',
    '_captchaSolved':    '_pd',
    '_isReady':          '_pe',
    '_wasDisabled':      '_pf',
    'varZero':           '_pg',
    'domZero':           '_ph',
    'hookTimers':        '_pi',
    'hookDate':          '_pj',
    'seedDisabled':      '_pk',
    'waitForSolution':   '_pl',
    '_extractUrl':       '_pm',
    '_isExternal':       '_pn',
    '_solveMath':        '_po',
    '_solveDigitOrder':  '_pp',
    '_solveVisibleMath': '_pq',
    '_spoofGlobals':     '_pr',
    '_spoofFAB':         '_ps',
    '_spoofBaitGeometry':'_pt',
    '_blockAABScripts':  '_pu',
    '_blockAABRequests': '_pv',
    '_blockPopunders':   '_pw',
    '_scanDOM':          '_px',
    '_watchDOM':         '_py',
    '_dismiss':          '_pz',
    '_isWall':           '_p10',
    '_timerHooked':      '_p11',
    '_dateHooked':       '_p12',
    '_hooked':           '_p13',
    '_watching':         '_p14',
    '_destUrl':          '_p15',
    '_collapse':         '_p16',
    '_proceed':          '_p17',
    '_execute':          '_p18',
    '_toast':            '_p19',
    '_badge':            '_p1a',
    '_done':             '_p1b',
    '_obs':              '_p1c',
    '_poll':             '_p1d',
    '_elapsed':          '_p1e',
    '_fade':             '_p1f',
    '_go':               '_p1g',
}

def mangle_symbols(body):
    for orig, repl in SYMBOLS.items():
        # Word-boundary replacement, skip strings already replaced
        body = re.sub(r'(?<![_a-zA-Z0-9])' + re.escape(orig) + r'(?![_a-zA-Z0-9])', repl, body)
    return body


# ── 4. String fragmentation ───────────────────────────────────────────────────
# Patterns that identify "greppable" strings worth fragmenting.
# Matches CSS selectors starting with # or ., and multi-word strings.
_FRAG_RE = re.compile(
    r"(?<!\+)'("
    r"(?:#|\.)[a-zA-Z][a-zA-Z0-9_\-:.()]{3,}"  # #id or .class selectors
    r"|[a-z][a-z0-9]{2,}\.(io|com|net|in|org|xyz|click|app|site|online)"  # hostnames
    r"|(?:free|get|start|create|slow|normal|generate|visit|access|click) [a-z ]{3,}"  # multi-word
    r")'(?!\s*\+)"
)

def _chunk(s):
    parts, i = [], 0
    while i < len(s):
        size = random.randint(2, 4)
        parts.append(s[i:i + size])
        i += size
    inner = ','.join(f"'{p}'" for p in parts)
    return f"[{inner}].join('')"

def fragment_strings(body):
    def _repl(m):
        s = m.group(1)
        if len(s) < 4 or any(c in s for c in ['$', '{', '\\', '\n']):
            return m.group(0)
        return _chunk(s)
    return _FRAG_RE.sub(_repl, body)


# ── 5. Char-code encoding ─────────────────────────────────────────────────────
# Any remaining identifiable selector strings get encoded as charCode arrays.
# [65,66].map(function(c){return String.fromCharCode(c)}).join('') == 'AB'
# No eval() — pure map+fromCharCode.
_CHARCODE_RE = re.compile(
    r"(?<!\+)'("
    r"(?:#|\.)[a-zA-Z][a-zA-Z0-9_\-:.()]{5,}"   # #id or .class still in plaintext
    r"|input\[[^\]']{5,}\]"                        # attribute selectors
    r"|button[a-z .#\[\]\"=:]{5,}"                # button selectors
    r"|a\.[a-z][a-z\-]{5,}"                        # link selectors
    r")'(?!\s*[+,])"
)

def charcode_encode(body):
    def _enc(m):
        s = m.group(1)
        if len(s) < 5 or any(c in s for c in ['\\', '\n']):
            return m.group(0)
        codes = ','.join(str(ord(c)) for c in s)
        return f"[{codes}].map(function(_c){{return String.fromCharCode(_c)}}).join('')"
    return _CHARCODE_RE.sub(_enc, body)


# ── 6. Dead code injection ────────────────────────────────────────────────────
# Inert code blocks that look like normal shortlink page utility code.
# These obscure the real logic by adding visual noise.

_DEAD = [
    'var _bspT=Date.now();void(_bspT>0);',
    '!function(){var _n=navigator.userAgent.length;void(_n);}();',
    'try{void(window.performance&&window.performance.now());}catch(_x){}',
    'var _bspR=!!document.querySelector;void(_bspR);',
    '!function(){var _m=Math.round;void(_m);}();',
    'try{void(Object.keys&&Object.keys({}).length===0);}catch(_x){}',
    'var _bspF=typeof window.fetch==="function";void(_bspF);',
    '!function(){var _d=document.readyState;void(_d);}();',
    'try{void(window.location&&window.location.protocol);}catch(_x){}',
    'var _bspH=window.history&&window.history.length;void(_bspH);',
]

def _next_word(s, i):
    n = len(s)
    while i < n:
        if s[i] in ' \t\r\n':
            i += 1
            continue
        if s[i] == '/' and i + 1 < n and s[i + 1] == '/':
            j = _line_end(s, i)
            i = n if j == -1 else j + 1
            continue
        if s[i] == '/' and i + 1 < n and s[i + 1] == '*':
            j = s.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        break
    if i >= n or not (s[i].isalpha() or s[i] in '_$'):
        return ''
    j = i
    while j < n and (s[j].isalnum() or s[j] in '_$'):
        j += 1
    return s[i:j]


def _skip_ws_and_comments(s, i):
    n = len(s)
    while i < n:
        if s[i] in ' \t\r\n\v\f\u2028\u2029':
            i += 1
            continue
        if s[i] == '/' and i + 1 < n and s[i + 1] == '/':
            j = _line_end(s, i)
            i = n if j == -1 else j + 1
            continue
        if s[i] == '/' and i + 1 < n and s[i + 1] == '*':
            j = s.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        break
    return i


def _directive_prologue_end(body):
    """Index just after the last directive (leading string-literal statement).

    Statements may only be injected after the whole directive prologue; inserting
    one between directives ends the prologue early and can disable 'use strict'.
    """
    i = 0
    n = len(body)
    end = 0
    while True:
        j = _skip_ws_and_comments(body, i)
        if j >= n or body[j] not in ('"', "'"):
            break
        k = _skip_string(body, j, body[j])
        m = _skip_ws_and_comments(body, k)
        if m < n and body[m] == ';':
            end = m + 1
            i = m + 1
            continue
        if m >= n or any(ch in _LINE_TERMINATORS for ch in body[k:m]):
            end = k
            i = k
            continue
        break
    return end


def _top_level_statement_positions(body):
    positions = []
    i = 0
    n = len(body)
    paren = bracket = brace = 0
    while i < n:
        c = body[i]
        if c in ('"', "'"):
            i = _skip_string(body, i, c)
            continue
        if c == '`':
            i = _skip_template(body, i)
            continue
        if c == '/' and i + 1 < n and body[i + 1] == '/':
            j = _line_end(body, i)
            i = n if j == -1 else j
            continue
        if c == '/' and i + 1 < n and body[i + 1] == '*':
            j = body.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == '/' and _regex_allowed(body, i):
            i = _skip_regex(body, i)
            continue
        if c == '(':
            paren += 1
        elif c == ')':
            paren = max(0, paren - 1)
        elif c == '[':
            bracket += 1
        elif c == ']':
            bracket = max(0, bracket - 1)
        elif c == '{':
            brace += 1
        elif c == '}':
            brace = max(0, brace - 1)
        elif c == ';' and paren == 0 and bracket == 0 and brace == 0:
            # A semicolon before 'else', 'catch', 'finally' or the 'while'
            # of do...while is not a complete top-level boundary.
            if _next_word(body, i + 1) not in ('while', 'else', 'catch', 'finally'):
                positions.append(i + 1)
        i += 1
    end = len(body.rstrip())
    if not positions or positions[-1] < end:
        positions.append(end)
    prologue_end = _directive_prologue_end(body)
    return [pos for pos in positions if pos >= prologue_end]


def inject_dead_code(body):
    lines = body.splitlines()
    n = len(lines)
    if n < 40:
        return body
    # Insert dead statements only at top-level statement boundaries; a statement
    # inserted inside an expression, object literal or template breaks syntax.
    positions = _top_level_statement_positions(body)
    inserts = {}
    for _ in range(min(4, n // 25) or 1):
        pos = random.choice(positions)
        inserts.setdefault(pos, []).append(random.choice(_DEAD))
    for pos in sorted(inserts, reverse=True):
        block = '\n'.join(inserts[pos])
        body = body[:pos] + '\n' + block + '\n' + body[pos:]
    return body


# ── 7. Whitespace collapse ────────────────────────────────────────────────────
def collapse_whitespace(body):
    body = re.sub(r'\n{3,}', '\n\n', body)
    body = re.sub(r'[ \t]+\n', '\n', body)
    return body.strip()


# ── Main ──────────────────────────────────────────────────────────────────────
def _js_syntax_error(path):
    import shutil, subprocess
    node = shutil.which('node')
    if not node:
        return None
    proc = subprocess.run([node, '--check', str(path)], capture_output=True, text=True)
    if proc.returncode == 0:
        return None
    return proc.stderr.strip()[:500]


def obfuscate_file(target_path):
    if not target_path.exists():
        print(f'  Target not found: {target_path}')
        return

    code = target_path.read_text(encoding='utf-8')
    input_error = _js_syntax_error(target_path)
    if input_error:
        print(f'  Skipping {target_path.name}: input is not valid JavaScript: {input_error}')
        return

    # Split: header (untouched) | body (obfuscated)
    tag = '// ==/UserScript=='
    idx = code.find(tag)
    if idx == -1:
        print(f'  UserScript header not found in {target_path.name} — aborting')
        return
    idx = code.index('\n', idx) + 1
    header = code[:idx]
    body   = code[idx:]

    orig_len = len(code)
    _seed(body)

    body = strip_comments(body)
    body = strip_logs(body)
    body = mangle_symbols(body)
    body = fragment_strings(body)
    body = charcode_encode(body)
    body = inject_dead_code(body)
    body = collapse_whitespace(body)

    result = header + '\n' + body + '\n'

    # Never overwrite the published script with invalid JavaScript.
    check_path = target_path.with_name(target_path.name + '.check.js')
    check_path.write_text(result, encoding='utf-8')
    try:
        output_error = _js_syntax_error(check_path)
        if output_error:
            raise RuntimeError(
                f'JS syntax check failed for {target_path.name}: {output_error}'
            )
    finally:
        check_path.unlink(missing_ok=True)

    target_path.write_text(result, encoding='utf-8')

    print(f'  Hardening done: {orig_len:,} → {len(result):,} chars ({target_path.name})')


def main():
    targets = [
        ROOT / 'Bypass_Shortlinks.user.js',
        ROOT / 'Bypass_Shortlinks_Original.user.js',
    ]
    for target in targets:
        obfuscate_file(target)


if __name__ == '__main__':
    main()
