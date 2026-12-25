"""
cssselect.parser
================

Tokenizer, parser and parsed objects for CSS selectors.


:copyright: (c) 2007-2012 Ian Bicking and contributors.
See AUTHORS for more details.
:license: BSD, see LICENSE for more details.

"""

from __future__ import annotations

import re
import sys
from typing import (
    TYPE_CHECKING,
    Literal,
    Protocol,
    Self,
    TypeAlias,
    Union,
    cast,
    overload,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence


def ascii_lower(string: str) -> str:
    """Lower-case, but only in the ASCII range."""
    return string.encode("utf8").lower().decode("utf8")


class SelectorError(Exception):
    """Common parent for :class:`SelectorSyntaxError` and
    :class:`ExpressionError`.

    You can just use ``except SelectorError:`` when calling
    :meth:`~GenericTranslator.css_to_xpath` and handle both exceptions types.

    """


class SelectorSyntaxError(SelectorError, SyntaxError):
    """Parsing a selector that does not match the grammar."""


#### Parsed objects

Tree: TypeAlias = Union[
    "Element",
    "Hash",
    "Class",
    "Function",
    "Pseudo",
    "Attrib",
    "Negation",
    "Relation",
    "Matching",
    "SpecificityAdjustment",
    "CombinedSelector",
]
PseudoElement: TypeAlias = Union["FunctionalPseudoElement", str]


def _pseudo_classes_canonical(tree: Tree) -> str:
    canonical = tree.canonical()
    # The tree is rooted at a universal element, whose canonical form
    # starts with "*"; only the pseudo-classes are written out.
    if canonical.startswith("*:"):
        return canonical[1:]
    return canonical


class Selector:
    """
    Represents a parsed selector.

    :meth:`~GenericTranslator.selector_to_xpath` accepts this object,
    but ignores :attr:`pseudo_element`. It is the user’s responsibility
    to account for pseudo-elements and reject selectors with unknown
    or unsupported pseudo-elements.

    """

    def __init__(
        self,
        tree: Tree,
        pseudo_element: PseudoElement | None = None
    pseudo_classes: Tree | None = None,
        pseudo_element_pseudo_classes: Tree | None = None,
    ) -> None:
        self.parsed_tree = tree
        if pseudo_element is not None and not isinstance(
            pseudo_element, FunctionalPseudoElement
        ):
            pseudo_element = ascii_lower(pseudo_element)
        #: A :class:`FunctionalPseudoElement`,
        #: or the identifier for the pseudo-element as a string,
        #  or ``None``.
        #:
        #: +-------------------------+----------------+--------------------------------+
        #: |                         | Selector       | Pseudo-element                 |
        #: +=========================+================+================================+
        #: | CSS3 syntax             | ``a::before``  | ``'before'``                   |
        #: +-------------------------+----------------+--------------------------------+
        #: | Older syntax            | ``a:before``   | ``'before'``                   |
        #: +-------------------------+----------------+--------------------------------+
        #: | From the Lists3_ draft, | ``li::marker`` | ``'marker'``                   |
        #: | not in Selectors3       |                |                                |
        #: +-------------------------+----------------+--------------------------------+
        #: | Invalid pseudo-class    | ``li:marker``  | ``None``                       |
        #: +-------------------------+----------------+--------------------------------+
        #: | Functional              | ``a::foo(2)``  | ``FunctionalPseudoElement(…)`` |
        #: +-------------------------+----------------+--------------------------------+
        #:
        #: .. _Lists3: http://www.w3.org/TR/2011/WD-css3-lists-20110524/#marker-pseudoelement
        self.pseudo_element = pseudo_element
        # Pseudo-classes following the pseudo-element, e.g. :hover in
        # "a::before:hover". They are kept apart from the parsed tree so
        # that "a::before:hover" and "a:hover::before" stay distinct.
        self.pseudo_element_pseudo_classes = pseudo_element_pseudo_classes

    def __repr__(self) -> str:
        if isinstance(self.pseudo_element, FunctionalPseudoElement):
            pseudo_element = repr(self.pseudo_element)
        elif self.pseudo_element:
            pseudo_element = f"::{self.pseudo_element}"
        else:
            pseudo_element = ""
        if self.pseudo_element_pseudo_classes is not None:
            pseudo_element += _pseudo_classes_canonical(
                self.pseudo_element_pseudo_classes
            )
        return f"{self.__class__.__name__}[{self.parsed_tree!r}{pseudo_element}]"

    def canonical(self) -> str:
        """Return a CSS representation for this selector (a string)"""
        if isinstance(self.pseudo_element, FunctionalPseudoElement):
            pseudo_element = f"::{self.pseudo_element.canonical()}"
        elif self.pseudo_element:
            pseudo_element = f"::{_serialize_ident(self.pseudo_element)}"
        else:
            pseudo_element = ""
        if self.pseudo_element_pseudo_classes is not None:
            pseudo_element += _pseudo_classes_canonical(
                self.pseudo_element_pseudo_classes
            )
        res = f"{self.parsed_tree.canonical()}{pseudo_element}"
        # Strip a redundant universal selector from e.g. "*.foo" (but not
        # from e.g. "* > foo").
        if len(res) > 1 and res[0] == "*" and res[1] in "#.[:":
            res = res[1:]
        return res

    def specificity(self) -> tuple[int, int, int]:
        """Return the specificity_ of this selector as a tuple of 3 integers.

        .. _specificity: http://www.w3.org/TR/selectors/#specificity

        """
        a, b, c = self.parsed_tree.specificity()
        if self.pseudo_element:
            c += 1
        if self.pseudo_element_pseudo_classes is not None:
            a2, b2, c2 = self.pseudo_element_pseudo_classes.specificity()
            a, b, c = a + a2, b + b2, c + c2
        return a, b, c


class Class:
    """
    Represents selector.class_name
    """

    def __init__(self, selector: Tree, class_name: str) -> None:
        self.selector = selector
        self.class_name = class_name

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}[{self.selector!r}.{self.class_name}]"

    def canonical(self) -> str:
        return f"{self.selector.canonical()}.{_serialize_ident(self.class_name)}"

    def specificity(self) -> tuple[int, int, int]:
        a, b, c = self.selector.specificity()
        b += 1
        return a, b, c


class FunctionalPseudoElement:
    """
    Represents selector::name(arguments)

    .. attribute:: name

        The name (identifier) of the pseudo-element, as a string.

    .. attribute:: arguments

        The arguments of the pseudo-element, as a list of tokens.

        **Note:** tokens are not part of the public API,
        and may change between cssselect versions.
        Use at your own risks.

    """

    def __init__(self, name: str, arguments: Sequence[Token]):
        self.name = ascii_lower(name)
        self.arguments = arguments

    def __repr__(self) -> str:
        token_values = [token.value for token in self.arguments]
        return f"{self.__class__.__name__}[::{self.name}({token_values!r})]"

    def argument_types(self) -> list[str]:
        return [token.type for token in self.arguments]

    def canonical(self) -> str:
        args = "".join(token.css() for token in self.arguments)
        return f"{_serialize_ident(self.name)}({args})"


class Function:
    """
    Represents selector:name(expr)
    """

    def __init__(self, selector: Tree, name: str, arguments: Sequence[Token]) -> None:
        self.selector = selector
        self.name = ascii_lower(name)
        self.arguments = arguments

    def __repr__(self) -> str:
        token_values = [token.value for token in self.arguments]
        return f"{self.__class__.__name__}[{self.selector!r}:{self.name}({token_values!r})]"

    def argument_types(self) -> list[str]:
        return [token.type for token in self.arguments]

    def canonical(self) -> str:
        args = "".join(token.css() for token in self.arguments)
        return f"{self.selector.canonical()}:{_serialize_ident(self.name)}({args})"

    def specificity(self) -> tuple[int, int, int]:
        a, b, c = self.selector.specificity()
        b += 1
        return a, b, c


class Pseudo:
    """
    Represents selector:ident
    """

    def __init__(self, selector: Tree, ident: str) -> None:
        self.selector = selector
        self.ident = ascii_lower(ident)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}[{self.selector!r}:{self.ident}]"

    def canonical(self) -> str:
        return f"{self.selector.canonical()}:{_serialize_ident(self.ident)}"

    def specificity(self) -> tuple[int, int, int]:
        a, b, c = self.selector.specificity()
        b += 1
        return a, b, c


class Negation:
    """
    Represents selector:not(subselector)
    """

    def __init__(self, selector: Tree, subselector: Tree) -> None:
        self.selector = selector
        self.subselector = subselector

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}[{self.selector!r}:not({self.subselector!r})]"

    def canonical(self) -> str:
        subsel = self.subselector.canonical()
        # Strip a redundant universal selector from e.g. "*.foo" (but not
        # from e.g. "* > foo").
        if len(subsel) > 1 and subsel[0] == "*" and subsel[1] in "#.[:":
            subsel = subsel[1:]
        return f"{self.selector.canonical()}:not({subsel})"

    def specificity(self) -> tuple[int, int, int]:
        a1, b1, c1 = self.selector.specificity()
        a2, b2, c2 = self.subselector.specificity()
        return a1 + a2, b1 + b2, c1 + c2


def _combinator_prefix(combinator: Token) -> str:
    # The descendant combinator is implicit in :has() arguments.
    if combinator.value == " ":
        return ""
    return f"{combinator.value} "


class Relation:
    """
    Represents selector:has(relative_selector_list)

    .. attribute:: arguments

        The relative selector list, as a list of ``(combinator, selector)``
        pairs. *combinator* is the leading combinator token of the argument,
        which is a space token when the argument does not spell one out.

    """

    def __init__(self, selector: Tree, arguments: Sequence[tuple[Token, Selector]]):
        self.selector = selector
        self.arguments = arguments

    def __repr__(self) -> str:
        args_str = ", ".join(
            f"{_combinator_prefix(combinator)}{subselector!r}"
            for combinator, subselector in self.arguments
        )
        return f"{self.__class__.__name__}[{self.selector!r}:has({args_str})]"

    def canonical(self) -> str:
        args_str = ", ".join(
            f"{_combinator_prefix(combinator)}{subselector.canonical()}"
            for combinator, subselector in self.arguments
        )
        return f"{self.selector.canonical()}:has({args_str})"

    def specificity(self) -> tuple[int, int, int]:
        a1, b1, c1 = self.selector.specificity()
        a2, b2, c2 = max(subselector.specificity() for _, subselector in self.arguments)
        return a1 + a2, b1 + b2, c1 + c2


class Matching:
    """
    Represents selector:is(selector_list)
    """

    def __init__(self, selector: Tree, selector_list: Iterable[Tree]):
        self.selector = selector
        self.selector_list = selector_list

    def __repr__(self) -> str:
        args_str = ", ".join(repr(s) for s in self.selector_list)
        return f"{self.__class__.__name__}[{self.selector!r}:is({args_str})]"

    def canonical(self) -> str:
        selector_arguments = []
        for s in self.selector_list:
            selarg = s.canonical()
            if len(selarg) > 1 and selarg[0] == "*" and selarg[1] in "#.[:":
                selarg = selarg[1:]
            selector_arguments.append(selarg)
        args_str = ", ".join(selector_arguments)
        return f"{self.selector.canonical()}:is({args_str})"

    def specificity(self) -> tuple[int, int, int]:
        a1, b1, c1 = self.selector.specificity()
        a2, b2, c2 = max(x.specificity() for x in self.selector_list)
        return a1 + a2, b1 + b2, c1 + c2


class SpecificityAdjustment:
    """
    Represents selector:where(selector_list)
    Same as selector:is(selector_list), but its specificity is always 0
    """

    def __init__(self, selector: Tree, selector_list: list[Tree]):
        self.selector = selector
        self.selector_list = selector_list

    def __repr__(self) -> str:
        args_str = ", ".join(repr(s) for s in self.selector_list)
        return f"{self.__class__.__name__}[{self.selector!r}:where({args_str})]"

    def canonical(self) -> str:
        selector_arguments = []
        for s in self.selector_list:
            selarg = s.canonical()
            if len(selarg) > 1 and selarg[0] == "*" and selarg[1] in "#.[:":
                selarg = selarg[1:]
            selector_arguments.append(selarg)
        args_str = ", ".join(selector_arguments)
        return f"{self.selector.canonical()}:where({args_str})"

    def specificity(self) -> tuple[int, int, int]:
        # :where() itself contributes no specificity, but the compound
        # selector it applies to does.
        return self.selector.specificity()


class Attrib:
    """
    Represents selector[namespace|attrib operator value flag]

    *flag* is ``'i'`` for a case-insensitive value match, ``'s'`` for a
    case-sensitive one, and `None` when the selector sets neither.
    """

    @overload
    def __init__(
        self,
        selector: Tree,
        namespace: str | None,
        attrib: str,
        operator: Literal["exists"],
        value: None,
        flag: None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        selector: Tree,
        namespace: str | None,
        attrib: str,
        operator: str,
        value: Token,
        flag: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        selector: Tree,
        namespace: str | None,
        attrib: str,
        operator: str,
        value: Token | None,
        flag: str | None = None,
    ) -> None:
        self.selector = selector
        self.namespace = namespace
        self.attrib = attrib
        self.operator = operator
        self.value = value
        self.flag = flag

    def __repr__(self) -> str:
        attrib = f"{self.namespace}|{self.attrib}" if self.namespace else self.attrib
        if self.operator == "exists":
            return f"{self.__class__.__name__}[{self.selector!r}[{attrib}]]"
        assert self.value is not None
        flag = f" {self.flag}" if self.flag else ""
        return f"{self.__class__.__name__}[{self.selector!r}[{attrib} {self.operator} {self.value.value!r}{flag}]]"

    def canonical(self) -> str:
        attrib = _serialize_ident(self.attrib)
        if self.namespace:
            namespace = (
                "*" if self.namespace == "*" else _serialize_ident(self.namespace)
            )
            attrib = f"{namespace}|{attrib}"

        if self.operator == "exists":
            op = attrib
        else:
            assert self.value is not None
            flag = f" {self.flag}" if self.flag else ""
            op = f"{attrib}{self.operator}{self.value.css()}{flag}"

        return f"{self.selector.canonical()}[{op}]"

    def specificity(self) -> tuple[int, int, int]:
        a, b, c = self.selector.specificity()
        b += 1
        return a, b, c


class Element:
    """
    Represents namespace|element

    `None` is for the universal selector '*'. `namespace` is ``"*"``
    for the explicit namespace wildcard, e.g. ``*|div``, and `None`
    both for an unprefixed element and for the explicit ``|div``
    no-namespace syntax. ``|*`` (any element with no namespace) has
    `namespace` ``""``.

    """

    def __init__(
        self, namespace: str | None = None, element: str | None = None
    ) -> None:
        self.namespace = namespace
        self.element = element

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}[{self.canonical()}]"

    def canonical(self) -> str:
        element = _serialize_ident(self.element) if self.element else "*"
        if self.namespace is not None:
            namespace = (
                "*" if self.namespace == "*" else _serialize_ident(self.namespace)
            )
            element = f"{namespace}|{element}"
        return element

    def specificity(self) -> tuple[int, int, int]:
        if self.element:
            return 0, 0, 1
        return 0, 0, 0


class Hash:
    """
    Represents selector#id
    """

    def __init__(self, selector: Tree, id: str) -> None:  # noqa: A002
        self.selector = selector
        self.id = id

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}[{self.selector!r}#{self.id}]"

    def canonical(self) -> str:
        return f"{self.selector.canonical()}#{_serialize_ident(self.id)}"

    def specificity(self) -> tuple[int, int, int]:
        a, b, c = self.selector.specificity()
        a += 1
        return a, b, c


class CombinedSelector:
    def __init__(self, selector: Tree, combinator: str, subselector: Tree) -> None:
        assert selector is not None
        self.selector = selector
        self.combinator = combinator
        self.subselector = subselector

    def __repr__(self) -> str:
        comb = "<followed>" if self.combinator == " " else self.combinator
        return (
            f"{self.__class__.__name__}[{self.selector!r} {comb} {self.subselector!r}]"
        )

    def canonical(self) -> str:
        subsel = self.subselector.canonical()
        if len(subsel) > 1 and subsel[0] == "*" and subsel[1] in "#.[:":
            subsel = subsel[1:]
        combinator = " " if self.combinator == " " else f" {self.combinator} "
        return f"{self.selector.canonical()}{combinator}{subsel}"

    def specificity(self) -> tuple[int, int, int]:
        a1, b1, c1 = self.selector.specificity()
        a2, b2, c2 = self.subselector.specificity()
        return a1 + a2, b1 + b2, c1 + c2


#### Parser

# foo
_el_re = re.compile(r"^[ \t\r\n\f]*([a-zA-Z]+)[ \t\r\n\f]*$")

# foo#bar or #bar
_id_re = re.compile(r"^[ \t\r\n\f]*([a-zA-Z]*)#([a-zA-Z0-9_-]+)[ \t\r\n\f]*$")

# foo.bar or .bar
_class_re = re.compile(
    r"^[ \t\r\n\f]*([a-zA-Z]*)\.([a-zA-Z][a-zA-Z0-9_-]*)[ \t\r\n\f]*$"
)


def parse(css: str) -> list[Selector]:
    """Parse a CSS *group of selectors*.

    If you don't care about pseudo-elements or selector specificity,
    you can skip this and use :meth:`~GenericTranslator.css_to_xpath`.

    :param css:
        A *group of selectors* as a string.
    :raises:
        :class:`SelectorSyntaxError` on invalid selectors.
    :returns:
        A list of parsed :class:`Selector` objects, one for each
        selector in the comma-separated group.

    """
    # Fast path for simple cases
    match = _el_re.match(css)
    if match:
        return [Selector(Element(element=match.group(1)))]
    match = _id_re.match(css)
    if match is not None:
        return [Selector(Hash(Element(element=match.group(1) or None), match.group(2)))]
    match = _class_re.match(css)
    if match is not None:
        return [
            Selector(Class(Element(element=match.group(1) or None), match.group(2)))
        ]

    stream = TokenStream(tokenize(css))
    stream.source = css
    return list(parse_selector_group(stream))


#    except SelectorSyntaxError:
#        e = sys.exc_info()[1]
#        message = "%s at %s -> %r" % (
#            e, stream.used, stream.peek())
#        e.msg = message
#        e.args = tuple([message])
#        raise


def parse_selector_group(stream: TokenStream) -> Iterator[Selector]:
    stream.skip_whitespace()
    while 1:
        yield Selector(*parse_selector(stream))
        if stream.peek() == ("DELIM", ","):
            stream.next()
            stream.skip_whitespace()
        else:
            break


def parse_selector(
    stream: TokenStream,
) -> tuple[Tree, PseudoElement | None, Tree | None]:
    result, pseudo_element, pseudo_classes = parse_simple_selector(stream)
    while 1:
        stream.skip_whitespace()
        peek = stream.peek()
        if peek in (("EOF", None), ("DELIM", ",")):
            break
        if pseudo_element:
            raise SelectorSyntaxError(
                f"Got pseudo-element ::{pseudo_element} not at the end of a selector"
            )
        if peek.is_delim("+", ">", "~"):
            # A combinator
            combinator = cast("str", stream.next().value)
            stream.skip_whitespace()
        else:
            # By exclusion, the last parse_simple_selector() ended
            # at peek == ' '
            combinator = " "
        next_selector, pseudo_element, pseudo_classes = parse_simple_selector(stream)
        result = CombinedSelector(result, combinator, next_selector)
    return result, pseudo_element, pseudo_classes


# Selectors Level 4, section 3.6.3: a pseudo-element may be followed by
# any combination of the user action pseudo-classes and the logical
# combination pseudo-classes (:is(), :where(), :matches() and :not()).
# The logical combination pseudo-classes pass this restriction on to
# their arguments, so e.g. "::before:is(:hover)" is valid but
# "::before:is(.foo)" is not.
_USER_ACTION_PSEUDO_CLASSES = frozenset(
    {"hover", "active", "focus", "focus-visible", "focus-within"}
)
_LOGICAL_PSEUDO_CLASSES = frozenset({"is", "where", "matches", "not"})


def _is_universal_or_allowed(selector: Tree) -> bool:
    if isinstance(selector, Element):
        return selector.element is None and selector.namespace is None
    return _is_allowed_after_pseudo_element(selector)


def _is_allowed_after_pseudo_element(selector: Tree) -> bool:
    """Whether *selector*, a compound selector used as an argument of a
    logical combination pseudo-class following a pseudo-element, only
    contains pseudo-classes allowed in that position."""
    if isinstance(selector, Pseudo):
        base = selector.selector
        return (
            selector.ident in _USER_ACTION_PSEUDO_CLASSES
            and _is_universal_or_allowed(base)
        )
    if isinstance(selector, Negation):
        base = selector.selector
        return (
            _is_universal_or_allowed(base)
            and _is_allowed_after_pseudo_element(selector.subselector)
        )
    if isinstance(selector, (Matching, SpecificityAdjustment)):
        base = selector.selector
        return (
            _is_universal_or_allowed(base)
            and all(
                _is_allowed_after_pseudo_element(argument)
                for argument in selector.selector_list
            )
        )
    return False


def parse_simple_selector(
    stream: TokenStream,
    inside_negation: bool = False,
    inside_selector_list: bool = False,
    inside_relative_selector: bool = False,
) -> tuple[Tree, PseudoElement | None, Tree | None]:
    stream.skip_whitespace()
    selector_start = len(stream.used)
    # Whether the tokens preceding this compound selector (ignoring
    # whitespace) are the start of the input or a comma, for :scope.
    preceding = selector_start - 1
    while preceding >= 0 and stream.used[preceding].type == "S":
        preceding -= 1
    at_selector_start = preceding < 0 or stream.used[preceding].is_delim(",")
    peek = stream.peek()
    if peek.type == "IDENT" or peek == ("DELIM", "*"):
        if peek.type == "IDENT":
            namespace = stream.next().value
        else:
            stream.next()
            namespace = "*"
        if stream.peek() == ("DELIM", "|"):
            if peek.type == "IDENT" and namespace == "*":
                # An escaped "*" (e.g. "\*|f") is a prefix named "*",
                # not the namespace wildcard, and no XPath prefix can be "*".
                raise SelectorSyntaxError(f"Expected namespace prefix, got {peek}")
            stream.next()
            element = stream.next_ident_or_star()
        else:
            # An escaped "*" (e.g. "\*") is a type selector for elements
            # named "*", not the universal selector.
            element = namespace if peek.type == "IDENT" else None
            namespace = None
    else:
        element = namespace = None
    result: Tree = Element(namespace, element)
    pseudo_element: PseudoElement | None = None
    pseudo_classes: Tree | None = None
    while 1:
        peek = stream.peek()
        if peek.type in ("S", "EOF") or peek.is_delim(",", "+", ">", "~", ")"):
            break
        if pseudo_element and peek != ("DELIM", ":"):
            raise SelectorSyntaxError(
                f"Got pseudo-element ::{pseudo_element} not at the end of a selector"
            )
        if peek.type == "HASH":
            result = Hash(result, cast("str", stream.next().value))
        elif peek == ("DELIM", "."):
            stream.next()
            result = Class(result, stream.next_ident())
        elif peek == ("DELIM", "|"):
            # The explicit "no namespace" syntax, e.g. |div: only valid at
            # the very start of a simple selector.
            if len(stream.used) != selector_start:
                raise SelectorSyntaxError(f"Expected selector, got {peek}")
            stream.next()
            element = stream.next_ident_or_star()
            # Unlike *, |* only matches elements with no namespace.
            result = Element("" if element is None else None, element)
        elif peek == ("DELIM", "["):
            stream.next()
            result = parse_attrib(result, stream)
        elif peek == ("DELIM", ":"):
            stream.next()
            if stream.peek() == ("DELIM", ":"):
                if pseudo_element:
                    raise SelectorSyntaxError(
                        f"Got pseudo-element ::{pseudo_element} "
                        "not at the end of a selector"
                    )ector"
                    )
                stream.next()
                pseudo_element = stream.next_ident()
                if stream.peek() == ("DELIM", "("):
                    stream.next()
                    pseudo_element = FunctionalPseudoElement(
                        pseudo_element, parse_arguments(stream)
                    )
                continue
            ident = stream.next_ident()
            if ident.lower() in ("first-line", "first-letter", "before", "after"):
                # Special case: CSS 2.1 pseudo-elements can have a single ':'
                # Any new pseudo-element must have two.
                if pseudo_element:
                    raise SelectorSyntaxError(
                        f"Got pseudo-element ::{pseudo_element} "
                        "not at the end of a selector"
                    )ector"
                    )
                pseudo_element = str(ident)
                continue
            if stream.peek() != ("DELIM", "("):
                if (
                    pseudo_element
                    and ascii_lower(ident) not in _USER_ACTION_PSEUDO_CLASSES
                ):
                    raise SelectorSyntaxError(
                        f"Got pseudo-element ::{pseudo_element} "
                        "not at the end of a selector"
                    )ector"
                    )
                if pseudo_element:
                pseudo_classes = Pseudo(
                    pseudo_classes or Element(None, None), ident
                )
            else:
                result = Pseudo(result, ident)
                # :scope is only supported at the start of a selector,
                # i.e. never in :is()/:where()/:matches() or :has()
                # arguments (where a preceding comma separates arguments,
                # not selectors), and otherwise only when the tokens
                # preceding its compound selector are the start of the
                # input or a comma.
                if isinstance(result, Pseudo) and result.ident == "scope" and (
                    inside_selector_list
                    or inside_relative_selector
                    or not at_selector_start
                ):
                    raise SelectorSyntaxError(
                        'Got pseudo-class ":scope" not at the start of a selector'
                    )
                continue
            if pseudo_element and ascii_lower(ident) not in _LOGICAL_PSEUDO_CLASSES:
                raise SelectorSyntaxError(
                    f"Got pseudo-element ::{pseudo_element} "
                    "not at the end of a selector"
                    )ector"
                )
            stream.next()
            saved_result = result
            if pseudo_element:
                result = pseudo_classes or Element(None, None)
            stream.skip_whitespace()
            if ident.lower() == "not":
                if inside_selector_list:
                    raise SelectorSyntaxError(
                        ":not() is not supported inside :is(), :where() and :matches()"
                    )
                if inside_negation:
                    raise SelectorSyntaxError("Got nested :not()")
                argument, argument_pseudo_element, _ = parse_simple_selector(
                    stream, inside_negation=True
                )
                while 1:
                    # Whitespace before the closing parenthesis is not a
                    # descendant combinator.
                    stream.skip_whitespace()
                    peek = stream.peek()
                    if argument_pseudo_element:
                        raise SelectorSyntaxError(
                            f"Got pseudo-element ::{argument_pseudo_element} inside :not() at {peek.pos}"
                        )
                    if peek == ("DELIM", ")"):
                        stream.next()
                        break
                    if peek.is_delim("+", ">", "~"):
                        argument_combinator = cast("str", stream.next().value)
                        stream.skip_whitespace()
                    elif peek.type == "EOF" or peek.is_delim(","):
                        # A selector list is not supported in :not().
                        raise SelectorSyntaxError(f"Expected ')', got {peek}")
                    else:
                        argument_combinator = " "
                    next_selector, argument_pseudo_element, _ = parse_simple_selector(
                        stream, inside_negation=True
                    )
                    argument = CombinedSelector(
                        argument, argument_combinator, next_selector
                    )
                result = Negation(result, argument)
            elif ident.lower() == "has":
                result = Relation(result, parse_relative_selector(stream))
            elif ident.lower() in ("matches", "is"):
                selectors = parse_simple_selector_arguments(stream)
                result = Matching(result, selectors)
            elif ident.lower() == "where":
                selectors = parse_simple_selector_arguments(stream)
                result = SpecificityAdjustment(result, selectors)
            else:
                result = Function(result, ident, parse_arguments(stream))
            if pseudo_element:
                # A logical combination pseudo-class after a
                # pseudo-element passes the restriction on what may
                # follow the pseudo-element to its arguments.
                if isinstance(result, Negation):
                    arguments_allowed = _is_allowed_after_pseudo_element(
                        result.subselector
                    )
                elif isinstance(result, (Matching, SpecificityAdjustment)):
                    arguments_allowed = all(
                        _is_allowed_after_pseudo_element(argument)
                        for argument in result.selector_list
                    )
                else:  # pragma: no cover - rejected above
                    arguments_allowed = False
                pseudo_classes = result
                result = saved_result
                if not arguments_allowed:
                    raise SelectorSyntaxError(
                        f"Got pseudo-element ::{pseudo_element} "
                        "not at the end of a selector"
                    )    
        else:
            raise SelectorSyntaxError(f"Expected selector, got {peek}")
    if len(stream.used) == selector_start:
        raise SelectorSyntaxError(f"Expected selector, got {stream.peek()}")
    return result, pseudo_element, pseudo_classes


def parse_arguments(stream: TokenStream) -> list[Token]:  # noqa: RET503
    arguments: list[Token] = []
    while 1:
        stream.skip_whitespace()
        next_ = stream.next()
        if next_.type in ("IDENT", "STRING", "NUMBER") or next_ in [
            ("DELIM", "+"),
            ("DELIM", "-"),
        ]:
            arguments.append(next_)
        elif next_ == ("DELIM", ")"):
            return arguments
        else:
            raise SelectorSyntaxError(f"Expected an argument, got {next_}")


def parse_relative_selector(stream: TokenStream) -> list[tuple[Token, Selector]]:
    """Parse the relative selector list of a :has() argument, i.e. a
    comma-separated list of complex selectors, each optionally preceded by a
    combinator."""
    arguments = []
    while 1:
        stream.skip_whitespace()
        peek = stream.peek()
        if peek.is_delim("+", ">", "~"):
            combinator = stream.next()
            stream.skip_whitespace()
        else:
            combinator = Token("DELIM", " ", pos=peek.pos)
        result, pseudo_element, _ = parse_simple_selector(
            stream, inside_relative_selector=True
        )
        while 1:
            if pseudo_element:
                raise SelectorSyntaxError(
                    f"Got pseudo-element ::{pseudo_element} inside function"
                )
            # Whitespace before a comma or the closing parenthesis is not a
            # descendant combinator.
            stream.skip_whitespace()
            peek = stream.peek()
            if peek.is_delim(",", ")"):
                break
            if peek.type == "EOF":
                raise SelectorSyntaxError(f"Expected ')', got {peek}")
            if peek.is_delim("+", ">", "~"):
                argument_combinator = cast("str", stream.next().value)
                stream.skip_whitespace()
            else:
                argument_combinator = " "
            next_selector, pseudo_element, pseudo_classes = parse_simple_selector(stream)
            result = CombinedSelector(result, argument_combinator, next_selector)
        arguments.append((combinator, Selector(result)))
        if stream.next().is_delim(")"):
            break
    return arguments


def parse_simple_selector_arguments(stream: TokenStream) -> list[Tree]:
    arguments = []
    while 1:
        result, pseudo_element, _ = parse_simple_selector(
            stream, inside_selector_list=True
        )
        if pseudo_element:
            raise SelectorSyntaxError(
                f"Got pseudo-element ::{pseudo_element} inside function"
            )
        stream.skip_whitespace()
        next_ = stream.next()
        if next_ == ("DELIM", ","):
            stream.skip_whitespace()
            arguments.append(result)
        elif next_ == ("DELIM", ")"):
            arguments.append(result)
            break
        else:
            raise SelectorSyntaxError(f"Expected an argument, got {next_}")
    return arguments


def parse_attrib(selector: Tree, stream: TokenStream) -> Attrib:
    stream.skip_whitespace()
    attrib: str | None
    namespace: str | None
    op: str | None
    if stream.peek() == ("DELIM", "|"):
        # The explicit "no namespace" syntax, e.g. [|attr].
        stream.next()
        namespace = None
        attrib = stream.next_ident()
        op = None
    else:
        attrib = stream.next_ident_or_star()
        if attrib is None and stream.peek() != ("DELIM", "|"):
            raise SelectorSyntaxError(f"Expected '|', got {stream.peek()}")
        if stream.peek() == ("DELIM", "|"):
            stream.next()
            if attrib is not None and stream.peek() == ("DELIM", "="):
                namespace = None
                stream.next()
                op = "|="
            else:
                if attrib == "*":
                    # An escaped "*" (e.g. "[\*|attr]"), not the wildcard.
                    raise SelectorSyntaxError(
                        f"Expected namespace prefix, got {stream.used[-2]}"
                    )
                namespace = "*" if attrib is None else attrib
                attrib = stream.next_ident()
                op = None
        else:
            namespace = op = None
    if op is None:
        stream.skip_whitespace()
        next_ = stream.next()
        if next_ == ("DELIM", "]"):
            return Attrib(selector, namespace, cast("str", attrib), "exists", None)
        if next_ == ("DELIM", "="):
            op = "="
        elif next_.is_delim("^", "$", "*", "~", "|", "!") and (
            stream.peek() == ("DELIM", "=")
        ):
            op = cast("str", next_.value) + "="
            stream.next()
        else:
            raise SelectorSyntaxError(f"Operator expected, got {next_}")
    stream.skip_whitespace()
    value = stream.next()
    if value.type not in ("IDENT", "STRING"):
        raise SelectorSyntaxError(f"Expected string or ident, got {value}")
    stream.skip_whitespace()
    next_ = stream.next()
    flag = None
    if next_.type == "IDENT":
        flag = ascii_lower(cast("str", next_.value))
        if flag not in ("i", "s"):
            raise SelectorSyntaxError(f"Expected ']', got {next_}")
        stream.skip_whitespace()
        next_ = stream.next()
    if next_ != ("DELIM", "]"):
        raise SelectorSyntaxError(f"Expected ']', got {next_}")
    return Attrib(selector, namespace, cast("str", attrib), op, value, flag)


# An An+B integer: ASCII digits only, unlike int(), which also accepts other
# Unicode decimal digits, underscores and surrounding whitespace.
_match_series_integer = re.compile("[+-]?[0-9]+").fullmatch


def _parse_series_integer(s: str) -> int:
    if not _match_series_integer(s):
        raise ValueError(f"Invalid integer in series: {s!r}")
    return int(s)


# The B of An+B with whitespace: only around a sign that is a token of its
# own, as in "2n + 1" or "2n- 1".
_match_series_spaced_b = re.compile(" ?[+-] ?[0-9]+").fullmatch


def parse_series(tokens: Iterable[Token]) -> tuple[int, int]:
    """Parses the arguments for :nth-child() and friends."""
    parts = []
    end = None
    for token in tokens:
        if token.type == "STRING":
            raise ValueError("String tokens not allowed in series.")
        value = cast("str", token.value)
        if end is not None and token.pos != end:
            # Whitespace or a comment between two tokens, which must not
            # join them: "1 2" is not "12". An escaped identifier is longer
            # in the source than its value, but whitespace is allowed after
            # the identifier that ends An anyway.
            parts.append(" ")
        parts.append(value)
        end = token.pos + len(value)
    # The An+B microsyntax is ASCII-case-insensitive: 2N+1, EVEN, Odd...
    s = ascii_lower("".join(parts).strip())
    if s == "odd":
        return 2, 1
    if s == "even":
        return 2, 0
    if s == "n":
        return 1, 0
    if "n" not in s:
        # Just b
        return 0, _parse_series_integer(s)
    a, b = s.split("n", 1)
    a_as_int: int
    if not a:
        a_as_int = 1
    elif a in {"-", "+"}:
        a_as_int = int(a + "1")
    else:
        a_as_int = _parse_series_integer(a)
    if " " in b:
        if not _match_series_spaced_b(b):
            raise ValueError(f"Invalid integer in series: {b!r}")
        b = b.replace(" ", "")
    b_as_int = _parse_series_integer(b) if b else 0
    return a_as_int, b_as_int


#### Token objects


class Token(tuple[str, str | None]):  # noqa: SLOT001
    @overload
    def __new__(
        cls,
        type_: Literal["IDENT", "HASH", "STRING", "S", "DELIM", "NUMBER"],
        value: str,
        pos: int,
    ) -> Self: ...

    @overload
    def __new__(cls, type_: Literal["EOF"], value: None, pos: int) -> Self: ...

    def __new__(cls, type_: str, value: str | None, pos: int) -> Self:
        obj = tuple.__new__(cls, (type_, value))
        obj.pos = pos
        return obj

    def __repr__(self) -> str:
        return f"<{self.type} '{self.value}' at {self.pos}>"

    def is_delim(self, *values: str) -> bool:
        return self.type == "DELIM" and self.value in values

    pos: int

    @property
    def type(self) -> str:
        return self[0]

    @property
    def value(self) -> str | None:
        return self[1]

    def css(self) -> str:
        if self.type == "STRING":
            # Escape as CSS (repr() would use Python escapes, which mean
            # something else in CSS, e.g. '\n' is just the letter 'n').
            escaped = cast("str", self.value).replace("\\", "\\\\").replace("'", "\\'")
            escaped = _sub_string_control_char(_replace_string_control_char, escaped)
            return f"'{escaped}'"
        if self.type == "IDENT":
            return _serialize_ident(cast("str", self.value))
        return cast("str", self.value)


class EOFToken(Token):
    def __new__(cls, pos: int) -> Self:
        return Token.__new__(cls, "EOF", None, pos)

    def __repr__(self) -> str:
        return f"<{self.type} at {self.pos}>"


#### Tokenizer


class TokenMacros:
    unicode_escape = r"\\([0-9a-f]{1,6})(?:\r\n|[ \n\r\t\f])?"
    escape = unicode_escape + r"|\\[^\n\r\f0-9a-f]"
    string_escape = r"\\(?:\n|\r\n|\r|\f)|" + escape
    nonascii = r"[^\0-\177]"
    nmchar = f"[_a-z0-9-]|{escape}|{nonascii}"
    nmstart = f"[_a-z]|{escape}|{nonascii}"


class MatchFunc(Protocol):
    def __call__(
        self, string: str, pos: int = ..., endpos: int = ...
    ) -> re.Match[str] | None: ...


def _compile(pattern: str) -> MatchFunc:
    return re.compile(pattern % vars(TokenMacros), re.IGNORECASE).match


_match_whitespace = _compile(r"[ \t\r\n\f]+")
_match_number = _compile(r"[+-]?(?:[0-9]*\.[0-9]+|[0-9]+)")
_match_hash = _compile("#(?:%(nmchar)s)+")
_match_ident = _compile("-?(?:%(nmstart)s)(?:%(nmchar)s)*")
_match_string_by_quote = {
    "'": _compile(r"([^\n\r\f\\']|%(string_escape)s)*"),
    '"': _compile(r'([^\n\r\f\\"]|%(string_escape)s)*'),
}

# Each escape is decoded in a single left-to-right pass, so that the output
# of one escape is never read as (part of) another.
_sub_escape = re.compile(TokenMacros.unicode_escape + r"|\\(.)", re.IGNORECASE).sub
_sub_string_escape = re.compile(
    TokenMacros.unicode_escape + r"|\\(?:\n|\r\n|\r|\f)|\\(.)", re.IGNORECASE
).sub
_sub_string_control_char = re.compile(r"[\x00-\x1f\x7f]").sub

# CSS Syntax Level 3, §3.3: fold a raw U+0000 or surrogate code point to U+FFFD.
_sub_invalid_input_char = re.compile("[\x00\ud800-\udfff]").sub


def _replace_unicode(match: re.Match[str]) -> str:
    codepoint = int(match.group(1), 16)
    if codepoint == 0 or codepoint > sys.maxunicode or 0xD800 <= codepoint <= 0xDFFF:
        codepoint = 0xFFFD
    return chr(codepoint)


def _replace_escape(match: re.Match[str]) -> str:
    if match.group(1) is not None:
        return _replace_unicode(match)
    # A simple escape, or an escaped newline (only in strings).
    return match.group(2) or ""


def _replace_string_control_char(match: re.Match[str]) -> str:
    # The trailing space ends the escape sequence, in case the next
    # character is a hexadecimal digit.
    return f"\\{ord(match.group()):x} "


def unescape_ident(value: str) -> str:
    return _sub_escape(_replace_escape, value)


def _serialize_ident(value: str) -> str:
    """Serialize a string as a CSS identifier, escaping special characters.

    Implements the CSSOM "serialize an identifier" algorithm:
    https://drafts.csswg.org/cssom/#serialize-an-identifier
    """
    result = []
    for i, char in enumerate(value):
        code = ord(char)
        serialized = char
        if code == 0:
            serialized = "\N{REPLACEMENT CHARACTER}"
        elif code <= 0x1F or code == 0x7F:
            serialized = f"\\{code:x} "
        elif "0" <= char <= "9":
            if i == 0 or (i == 1 and value[0] == "-"):
                # An identifier cannot start with a digit
                # (or a '-' followed by a digit).
                serialized = f"\\{code:x} "
        elif char == "-":
            if len(value) == 1 or (i == 0 and value[1] == "-"):
                # CSSOM leaves a leading "--" unescaped (such identifiers
                # are valid since CSS Syntax 3), but the tokenizer only
                # implements the CSS 2.1 identifier grammar and would not
                # be able to parse the result, so escape the first "-".
                serialized = "\\-"
        elif not (
            code >= 0x80 or char == "_" or "a" <= char <= "z" or "A" <= char <= "Z"
        ):
            serialized = f"\\{char}"
        result.append(serialized)
    return "".join(result)


def tokenize(s: str) -> Iterator[Token]:
    # Preprocess the input stream (§3.3); the substitution is length-preserving.
    s = _sub_invalid_input_char("\N{REPLACEMENT CHARACTER}", s)
    pos = 0
    len_s = len(s)
    while pos < len_s:
        match = _match_whitespace(s, pos=pos)
        if match:
            yield Token("S", " ", pos)
            pos = match.end()
            continue

        match = _match_ident(s, pos=pos)
        if match:
            value = unescape_ident(match.group())
            yield Token("IDENT", value, pos)
            pos = match.end()
            continue

        match = _match_hash(s, pos=pos)
        if match:
            value = unescape_ident(match.group()[1:])
            yield Token("HASH", value, pos)
            pos = match.end()
            continue

        quote = s[pos]
        if quote in _match_string_by_quote:
            match = _match_string_by_quote[quote](s, pos=pos + 1)
            assert match, "Should have found at least an empty match"
            end_pos = match.end()
            if end_pos == len_s:
                raise SelectorSyntaxError(f"Unclosed string at {pos}")
            if s[end_pos] != quote:
                raise SelectorSyntaxError(f"Invalid string at {pos}")
            value = _sub_string_escape(_replace_escape, match.group())
            yield Token("STRING", value, pos)
            pos = end_pos + 1
            continue

        match = _match_number(s, pos=pos)
        if match:
            value = match.group()
            yield Token("NUMBER", value, pos)
            pos = match.end()
            continue

        pos2 = pos + 2
        if s[pos:pos2] == "/*":
            pos = s.find("*/", pos2)
            if pos == -1:
                pos = len_s
            else:
                pos += 2
            continue

        yield Token("DELIM", s[pos], pos)
        pos += 1

    assert pos == len_s
    yield EOFToken(pos)


class TokenStream:
    def __init__(self, tokens: Iterable[Token], source: str | None = None) -> None:
        self.used: list[Token] = []
        self.tokens = iter(tokens)
        self.source = source
        self.peeked: Token | None = None
        self._peeking = False
        self.next_token = self.tokens.__next__

    def next(self) -> Token:
        if self._peeking:
            self._peeking = False
            assert self.peeked is not None
            self.used.append(self.peeked)
            return self.peeked
        next_ = self.next_token()
        self.used.append(next_)
        return next_

    def peek(self) -> Token:
        if not self._peeking:
            self.peeked = self.next_token()
            self._peeking = True
        assert self.peeked is not None
        return self.peeked

    def next_ident(self) -> str:
        next_ = self.next()
        if next_.type != "IDENT":
            raise SelectorSyntaxError(f"Expected ident, got {next_}")
        return cast("str", next_.value)

    def next_ident_or_star(self) -> str | None:
        next_ = self.next()
        if next_.type == "IDENT":
            return next_.value
        if next_ == ("DELIM", "*"):
            return None
        raise SelectorSyntaxError(f"Expected ident or '*', got {next_}")

    def skip_whitespace(self) -> None:
        # A comment between two whitespace runs yields two consecutive
        # whitespace tokens, so a single check is not enough.
        while self.peek().type == "S":
            self.next()
