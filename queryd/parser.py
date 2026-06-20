"""Recursive-descent parser with a Pratt expression sub-parser.

The statement grammar (``SELECT ... FROM ... JOIN ... WHERE ...``) is parsed by
hand-written recursive descent. Scalar expressions use precedence-climbing
(Pratt parsing) so operator precedence and associativity come out correct
without an explosion of grammar rules.

Supported grammar (informal BNF)::

    select      ::= "SELECT" proj_list "FROM" table_ref join* where?
                    group_by? having? order_by? limit?
    proj_list   ::= proj ("," proj)*
    proj        ::= "*" | ident "." "*" | expr ("AS"? ident)?
    table_ref   ::= ident ("AS"? ident)?
    join        ::= "INNER"? "JOIN" table_ref "ON" expr
    where       ::= "WHERE" expr
    group_by    ::= "GROUP" "BY" expr ("," expr)*
    having      ::= "HAVING" expr
    order_by    ::= "ORDER" "BY" order_key ("," order_key)*
    order_key   ::= expr ("ASC" | "DESC")?
    limit       ::= "LIMIT" NUMBER

    expr        ::= or_expr           (Pratt; see _BINDING_POWER)
"""

from __future__ import annotations

from .ast import (
    BinaryOp,
    ColumnRef,
    Expr,
    FuncCall,
    Join,
    Literal,
    OrderKey,
    Projection,
    Select,
    TableRef,
    UnaryOp,
)
from .errors import ParseError
from .lexer import tokenize
from .tokens import Token, TokenType

_AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}

# Infix binding powers (left, right). Higher binds tighter.
# OR < AND < comparisons < (+,-) < (*,/)
_BINDING_POWER: dict[TokenType, tuple[int, int]] = {
    TokenType.OR: (1, 2),
    TokenType.AND: (3, 4),
    TokenType.EQ: (5, 6),
    TokenType.NEQ: (5, 6),
    TokenType.LT: (5, 6),
    TokenType.LTE: (5, 6),
    TokenType.GT: (5, 6),
    TokenType.GTE: (5, 6),
    TokenType.PLUS: (7, 8),
    TokenType.MINUS: (7, 8),
    TokenType.STAR: (9, 10),
    TokenType.SLASH: (9, 10),
}

# How each infix operator token renders in the AST ``BinaryOp.op`` field.
_OP_TEXT: dict[TokenType, str] = {
    TokenType.OR: "OR",
    TokenType.AND: "AND",
    TokenType.EQ: "=",
    TokenType.NEQ: "<>",
    TokenType.LT: "<",
    TokenType.LTE: "<=",
    TokenType.GT: ">",
    TokenType.GTE: ">=",
    TokenType.PLUS: "+",
    TokenType.MINUS: "-",
    TokenType.STAR: "*",
    TokenType.SLASH: "/",
}


class Parser:
    def __init__(self, source: str):
        self.source = source
        self.tokens = tokenize(source)
        self.pos = 0

    # -- token helpers -------------------------------------------------------
    @property
    def cur(self) -> Token:
        return self.tokens[self.pos]

    def _advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.type is not TokenType.EOF:
            self.pos += 1
        return tok

    def _check(self, *types: TokenType) -> bool:
        return self.cur.type in types

    def _match(self, *types: TokenType) -> Token | None:
        if self.cur.type in types:
            return self._advance()
        return None

    def _expect(self, ttype: TokenType, what: str | None = None) -> Token:
        if self.cur.type is not ttype:
            want = what or ttype.name
            raise ParseError(
                f"expected {want} but found {self.cur.value!r}",
                self.source,
                self.cur.pos,
            )
        return self._advance()

    # -- entry point ---------------------------------------------------------
    def parse(self) -> Select:
        stmt = self._parse_select()
        if self.cur.type is not TokenType.EOF:
            raise ParseError(
                f"unexpected trailing input {self.cur.value!r}",
                self.source,
                self.cur.pos,
            )
        return stmt

    # -- statement -----------------------------------------------------------
    def _parse_select(self) -> Select:
        self._expect(TokenType.SELECT)
        projections = self._parse_projections()
        self._expect(TokenType.FROM)
        from_ = self._parse_table_ref()
        joins = self._parse_joins()

        where = None
        if self._match(TokenType.WHERE):
            where = self._parse_expr()

        group_by: tuple[Expr, ...] = ()
        if self._match(TokenType.GROUP):
            self._expect(TokenType.BY)
            group_by = self._parse_expr_list()

        having = None
        if self._match(TokenType.HAVING):
            having = self._parse_expr()

        order_by: tuple[OrderKey, ...] = ()
        if self._match(TokenType.ORDER):
            self._expect(TokenType.BY)
            order_by = self._parse_order_keys()

        limit = None
        if self._match(TokenType.LIMIT):
            num = self._expect(TokenType.NUMBER)
            if "." in num.value:
                raise ParseError("LIMIT must be an integer", self.source, num.pos)
            limit = int(num.value)

        return Select(
            projections=projections,
            from_=from_,
            joins=joins,
            where=where,
            group_by=group_by,
            having=having,
            order_by=order_by,
            limit=limit,
        )

    def _parse_projections(self) -> tuple[Projection, ...]:
        items = [self._parse_projection()]
        while self._match(TokenType.COMMA):
            items.append(self._parse_projection())
        return tuple(items)

    def _parse_projection(self) -> Projection:
        # bare * -> all columns
        if self._match(TokenType.STAR):
            return Projection(expr=Literal(None), star=True)

        # t.* -> all columns of table t
        if self.cur.type is TokenType.IDENT and self.tokens[self.pos + 1].type is TokenType.DOT:
            if self.tokens[self.pos + 2].type is TokenType.STAR:
                table = self._advance().value
                self._advance()  # dot
                self._advance()  # star
                return Projection(expr=Literal(None), star=True, star_table=table)

        expr = self._parse_expr()
        alias = self._parse_optional_alias()
        return Projection(expr=expr, alias=alias)

    def _parse_optional_alias(self) -> str | None:
        if self._match(TokenType.AS):
            return self._expect(TokenType.IDENT, "alias").value
        # implicit alias: bare identifier directly following the expression
        if self.cur.type is TokenType.IDENT:
            return self._advance().value
        return None

    def _parse_table_ref(self) -> TableRef:
        name = self._expect(TokenType.IDENT, "table name").value
        alias = None
        if self._match(TokenType.AS):
            alias = self._expect(TokenType.IDENT, "table alias").value
        elif self.cur.type is TokenType.IDENT:
            alias = self._advance().value
        return TableRef(name=name, alias=alias)

    def _parse_joins(self) -> tuple[Join, ...]:
        joins: list[Join] = []
        while True:
            self._match(TokenType.INNER)  # optional INNER keyword
            if not self._match(TokenType.JOIN):
                # If we consumed INNER but there's no JOIN, that's an error.
                break
            table = self._parse_table_ref()
            self._expect(TokenType.ON)
            on = self._parse_expr()
            joins.append(Join(table=table, on=on, kind="inner"))
        return tuple(joins)

    def _parse_order_keys(self) -> tuple[OrderKey, ...]:
        keys = [self._parse_order_key()]
        while self._match(TokenType.COMMA):
            keys.append(self._parse_order_key())
        return tuple(keys)

    def _parse_order_key(self) -> OrderKey:
        expr = self._parse_expr()
        desc = False
        if self._match(TokenType.DESC):
            desc = True
        else:
            self._match(TokenType.ASC)
        return OrderKey(expr=expr, desc=desc)

    def _parse_expr_list(self) -> tuple[Expr, ...]:
        items = [self._parse_expr()]
        while self._match(TokenType.COMMA):
            items.append(self._parse_expr())
        return tuple(items)

    # -- expressions (Pratt / precedence climbing) ---------------------------
    def _parse_expr(self, min_bp: int = 0) -> Expr:
        left = self._parse_prefix()
        while True:
            ttype = self.cur.type
            bp = _BINDING_POWER.get(ttype)
            if bp is None or bp[0] < min_bp:
                break
            self._advance()
            right = self._parse_expr(bp[1])
            left = BinaryOp(op=_OP_TEXT[ttype], left=left, right=right)
        return left

    def _parse_prefix(self) -> Expr:
        tok = self.cur

        # unary NOT
        if tok.type is TokenType.NOT:
            self._advance()
            # NOT binds looser than comparisons but tighter than AND.
            operand = self._parse_expr(5)
            return UnaryOp(op="NOT", operand=operand)

        # unary minus
        if tok.type is TokenType.MINUS:
            self._advance()
            operand = self._parse_expr(9)  # binds tightly
            return UnaryOp(op="-", operand=operand)

        return self._parse_primary()

    def _parse_primary(self) -> Expr:
        tok = self.cur

        if tok.type is TokenType.LPAREN:
            self._advance()
            inner = self._parse_expr()
            self._expect(TokenType.RPAREN)
            return inner

        if tok.type is TokenType.NUMBER:
            self._advance()
            return Literal(_parse_number(tok.value))

        if tok.type is TokenType.STRING:
            self._advance()
            return Literal(tok.value)

        if tok.type is TokenType.NULL:
            self._advance()
            return Literal(None)
        if tok.type is TokenType.TRUE:
            self._advance()
            return Literal(True)
        if tok.type is TokenType.FALSE:
            self._advance()
            return Literal(False)

        if tok.type is TokenType.IDENT:
            return self._parse_ident_or_call()

        raise ParseError(
            f"unexpected token {tok.value!r} in expression", self.source, tok.pos
        )

    def _parse_ident_or_call(self) -> Expr:
        name_tok = self._advance()
        name = name_tok.value

        # function call: name ( ... )
        if self.cur.type is TokenType.LPAREN:
            self._advance()
            fname = name.upper()
            if self._match(TokenType.STAR):
                self._expect(TokenType.RPAREN)
                if fname != "COUNT":
                    raise ParseError(
                        f"only COUNT(*) is allowed, not {fname}(*)",
                        self.source,
                        name_tok.pos,
                    )
                return FuncCall(name="COUNT", star=True)
            args: list[Expr] = []
            if self.cur.type is not TokenType.RPAREN:
                args.append(self._parse_expr())
                while self._match(TokenType.COMMA):
                    args.append(self._parse_expr())
            self._expect(TokenType.RPAREN)
            if fname not in _AGGREGATES:
                raise ParseError(
                    f"unknown function {name!r}", self.source, name_tok.pos
                )
            if len(args) != 1:
                raise ParseError(
                    f"{fname} takes exactly one argument", self.source, name_tok.pos
                )
            return FuncCall(name=fname, args=tuple(args))

        # qualified column: table.column
        if self.cur.type is TokenType.DOT:
            self._advance()
            col_tok = self._expect(TokenType.IDENT, "column name")
            return ColumnRef(name=col_tok.value, table=name)

        return ColumnRef(name=name)


def _parse_number(text: str) -> int | float:
    return float(text) if "." in text else int(text)


def parse(source: str) -> Select:
    """Convenience wrapper."""
    return Parser(source).parse()
