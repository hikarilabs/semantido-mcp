"""Safe arithmetic evaluation over a whitelist of AST nodes. No eval()."""

import ast
import operator
from collections.abc import Callable

MAX_EXPRESSION_LENGTH = 200
MAX_EXPONENT = 100

Number = int | float

_BINARY: dict[type[ast.operator], Callable[[Number, Number], Number]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[Number], Number]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def evaluate(expression: str) -> Number:
    """Evaluate an arithmetic expression such as "(17 * 23) / 4".

    Only numbers, parentheses and + - * / // % ** are allowed. Raises ValueError for anything
    else, and ArithmeticError (e.g. ZeroDivisionError) when the maths itself fails.
    """
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ValueError(f"expression is longer than {MAX_EXPRESSION_LENGTH} characters")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"not a valid expression: {expression!r}") from exc
    return _eval(tree.body)


def _eval(node: ast.expr) -> Number:
    if isinstance(node, ast.Constant):
        value = node.value
        # bool is an int subclass and must be rejected.
        if isinstance(value, int | float) and not isinstance(value, bool):
            return value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise ValueError(f"exponents above {MAX_EXPONENT} are not allowed")
        result = _BINARY[type(node.op)](left, right)
        if isinstance(result, complex):  # a fractional power of a negative number
            raise ValueError("the result isn't a real number")
        return result
    raise ValueError(f"unsupported syntax: {type(node).__name__}")


def format_number(value: Number) -> str:
    """Drop a trailing .0 from whole floats and round away float noise (0.1 + 0.2 -> 0.3)."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.12g}"
    return str(value)
