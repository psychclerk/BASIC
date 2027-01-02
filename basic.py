"""PyBASIC Interpreter (refactored from PyLua).

PyBASIC dialect:
- ALL-CAPS keywords only (via BASIC_ALIASES + ident.isupper() gate).
- SUB / FUNCTION define callables (no DEF).
- No @ decorators, no dunders in source, no YIELD, no WITH, no ternary.
- ASYNC / AWAIT / ASSERT / PASS retained.
- Python interop (import, dunder dispatch, exceptions) preserved.
"""
import sys
import os
import types
import asyncio
from enum import Enum, auto
from dataclasses import dataclass, field
from typing import List, Optional, Any, Dict

sys.setrecursionlimit(10000)
sys.dont_write_bytecode = True
# Suppress __pycache__ next to this file. When run as __main__, no cache is
# written; but `import basic` from another script writes a cache BEFORE this
# module's body executes, so we clean up any stale __pycache__ on startup.
import shutil as _shutil_for_pycache
try:
    _here = os.path.dirname(os.path.abspath(__file__))
    _pycache = os.path.join(_here, '__pycache__')
    if os.path.isdir(_pycache):
        _shutil_for_pycache.rmtree(_pycache, ignore_errors=True)
except Exception:
    pass
del _shutil_for_pycache
INTERPRETER_DIR = os.path.dirname(os.path.abspath(__file__))

# ==================== TOKENS ====================
class TokenType(Enum):
    IDENTIFIER = auto(); INTEGER = auto(); FLOAT = auto(); STRING = auto()
    MULTILINE_STRING = auto(); NEWLINE = auto(); EOF = auto()
    PLUS = auto(); MINUS = auto(); STAR = auto(); SLASH = auto()
    FLOOR_DIV = auto(); MOD = auto(); POWER = auto()
    MATMUL = auto()
    EQ = auto(); EQEQ = auto(); NE = auto()
    LT = auto(); LTE = auto(); GT = auto(); GTE = auto()
    PLUS_EQ = auto(); MINUS_EQ = auto(); STAR_EQ = auto()
    SLASH_EQ = auto(); FLOOR_DIV_EQ = auto(); MOD_EQ = auto()
    LPAREN = auto(); RPAREN = auto(); LBRACKET = auto(); RBRACKET = auto()
    LBRACE = auto(); RBRACE = auto(); COMMA = auto(); DOT = auto(); COLON = auto()
    RANGE = auto(); BITWISE_OR = auto()
    AND = auto(); OR = auto(); NOT = auto(); IN = auto(); IS = auto()
    IF = auto(); THEN = auto(); ELSEIF = auto(); ELSE = auto(); END = auto()
    SWITCH = auto(); CASE = auto(); DEFAULT = auto()
    WHILE = auto(); DO = auto(); FOR = auto()
    BREAK = auto(); CONTINUE = auto(); RETURN = auto()
    SUB = auto(); CLASS = auto(); EXTENDS = auto(); SUPER = auto(); LAMBDA = auto()
    TRY = auto(); CATCH = auto(); FINALLY = auto(); RAISE = auto()
    IMPORT = auto(); FROM = auto(); AS = auto()
    TRUE = auto(); FALSE = auto(); NULL = auto()
    ASYNC = auto(); AWAIT = auto()
    ASSERT = auto(); PASS = auto()

# Canonical keyword -> TokenType. Used ONLY to validate BASIC_ALIASES targets
# and to build the alias table. There is NO native lowercase lookup path.
KEYWORDS = {
    'and': TokenType.AND, 'or': TokenType.OR, 'not': TokenType.NOT,
    'in': TokenType.IN, 'is': TokenType.IS,
    'if': TokenType.IF, 'then': TokenType.THEN, 'elseif': TokenType.ELSEIF,
    'else': TokenType.ELSE, 'end': TokenType.END,
    'switch': TokenType.SWITCH, 'case': TokenType.CASE, 'default': TokenType.DEFAULT,
    'while': TokenType.WHILE, 'do': TokenType.DO, 'for': TokenType.FOR,
    'break': TokenType.BREAK, 'continue': TokenType.CONTINUE, 'return': TokenType.RETURN,
    'sub': TokenType.SUB, 'class': TokenType.CLASS, 'extends': TokenType.EXTENDS,
    'super': TokenType.SUPER, 'lambda': TokenType.LAMBDA,
    'try': TokenType.TRY, 'catch': TokenType.CATCH, 'finally': TokenType.FINALLY,
    'raise': TokenType.RAISE, 'import': TokenType.IMPORT, 'from': TokenType.FROM,
    'as': TokenType.AS, 'true': TokenType.TRUE, 'false': TokenType.FALSE,
    'null': TokenType.NULL,
    'async': TokenType.ASYNC, 'await': TokenType.AWAIT,
    'assert': TokenType.ASSERT, 'pass': TokenType.PASS,
}

# Lowercase BASIC spelling -> canonical keyword. Looked up ONLY after the
# ident == ident.upper() gate, so uppercase forms (IF, SUB, FUNCTION, ...)
# work for every keyword while lowercase words stay identifiers.
BASIC_ALIASES = {
    # logical / boolean
    'and': 'and', 'or': 'or', 'not': 'not',
    'true': 'true', 'false': 'false', 'null': 'null', 'nothing': 'null',
    # control flow
    'if': 'if', 'then': 'then', 'else': 'else', 'elseif': 'elseif',
    'end': 'end',
    'endif': 'end', 'endwhile': 'end', 'endfor': 'end', 'endsub': 'end',
    'endfunction': 'end', 'endselect': 'end', 'endtry': 'end',
    'endclass': 'end', 'endswitch': 'end',
    'while': 'while', 'do': 'do', 'for': 'for',
    'break': 'break', 'continue': 'continue', 'return': 'return',
    'select': 'switch', 'switch': 'switch', 'case': 'case', 'default': 'default',
    'exit': 'break',
    'next': 'end',
    # callables / classes  (no 'def' — PyBASIC uses SUB / FUNCTION only)
    'sub': 'sub', 'function': 'sub',
    'class': 'class', 'extends': 'extends', 'inherits': 'extends',
    'super': 'super', 'mybase': 'super', 'parent': 'super',
    'lambda': 'lambda',
    # exceptions
    'try': 'try', 'catch': 'catch', 'finally': 'finally',
    'raise': 'raise', 'throw': 'raise',
    # imports
    'import': 'import', 'imports': 'import', 'from': 'from', 'as': 'as',
    # misc
    'async': 'async', 'await': 'await',
    'assert': 'assert', 'pass': 'pass',
    'in': 'in', 'is': 'is',
}

# Sanity: every alias target must be a real keyword.
for _basic_word, _canonical in BASIC_ALIASES.items():
    if _canonical not in KEYWORDS:
        raise ImportError(
            f"BASIC alias {_basic_word!r} -> {_canonical!r} is not a PyBASIC keyword")

# Completeness: every keyword must have >=1 alias so its uppercase form is
# recognised. Also assert no single-letter alias target exists (single caps
# letters must remain identifiers).
_missing_aliases = [kw for kw in KEYWORDS if kw not in BASIC_ALIASES.values()]
if _missing_aliases:
    raise ImportError(
        f"BASIC_ALIASES is missing entries for keywords: {_missing_aliases!r}")
if any(len(k) < 2 for k in BASIC_ALIASES):
    raise ImportError("BASIC_ALIASES must not contain single-letter aliases")

# Tokens after which a new statement begins (used by NEXT guard).
_STATEMENT_START_TOKENS = frozenset((
    TokenType.NEWLINE, TokenType.EOF, TokenType.THEN,
    TokenType.DO, TokenType.ELSE,
))


@dataclass
class Token:
    tok_type: TokenType
    value: Any
    line: int
    col: int
    def __repr__(self): return f"Token({self.tok_type.name}, {self.value!r}, L{self.line})"

# ==================== AST ====================
@dataclass
class Node:
    line: int = 0
    col: int = 0

@dataclass
class NullLiteral(Node): pass
@dataclass
class BoolLiteral(Node): value: bool = False
@dataclass
class IntLiteral(Node): value: int = 0
@dataclass
class FloatLiteral(Node): value: float = 0.0
@dataclass
class StringPart: type: str = ""; value: Any = None
@dataclass
class StringLiteral(Node): parts: List[StringPart] = field(default_factory=list)
@dataclass
class MultilineStringLiteral(Node): parts: List[StringPart] = field(default_factory=list)
@dataclass
class Identifier(Node): name: str = ""
@dataclass
class UnaryOp(Node): op: str = ""; operand: Optional[Node] = None
@dataclass
class BinaryOp(Node): op: str = ""; left: Optional[Node] = None; right: Optional[Node] = None
@dataclass
class ComparisonOp(Node): op: str = ""; left: Optional[Node] = None; right: Optional[Node] = None
@dataclass
class LogicalAnd(Node): left: Optional[Node] = None; right: Optional[Node] = None
@dataclass
class LogicalOr(Node): left: Optional[Node] = None; right: Optional[Node] = None
@dataclass
class NotIn(Node): left: Optional[Node] = None; right: Optional[Node] = None
@dataclass
class IsNot(Node): left: Optional[Node] = None; right: Optional[Node] = None
@dataclass
class MemberAccess(Node): obj: Optional[Node] = None; member: str = ""
@dataclass
class IndexAccess(Node): obj: Optional[Node] = None; index: Optional[Node] = None
@dataclass
class SliceAccess(Node): obj: Optional[Node] = None; start: Optional[Node] = None; stop: Optional[Node] = None; step: Optional[Node] = None
@dataclass
class FunctionCall(Node):
    func: Optional[Node] = None
    positional_args: List[Node] = field(default_factory=list)
    keyword_args: List[tuple] = field(default_factory=list)
    star_args: List[Node] = field(default_factory=list)
    double_star_kwargs: List[Node] = field(default_factory=list)
@dataclass
class LambdaExpr(Node): params: List[str] = field(default_factory=list); param_defaults: dict = field(default_factory=dict); body: Optional[Node] = None
@dataclass
class ListLiteral(Node): elements: List[Node] = field(default_factory=list)
@dataclass
class DictLiteral(Node): entries: List[tuple] = field(default_factory=list)
@dataclass
class TupleLiteral(Node): elements: List[Node] = field(default_factory=list)
@dataclass
class ListComprehension(Node): element_expr: Optional[Node] = None; loops: List[tuple] = field(default_factory=list)
@dataclass
class DictComprehension(Node): key_expr: Optional[Node] = None; value_expr: Optional[Node] = None; loops: List[tuple] = field(default_factory=list)
@dataclass
class SuperExpr(Node): pass
@dataclass
class Assignment(Node): targets: List[Node] = field(default_factory=list); values: List[Node] = field(default_factory=list)
@dataclass
class CompoundAssignment(Node): target: Optional[Node] = None; op: str = ""; value: Optional[Node] = None
@dataclass
class ExprStatement(Node): expr: Optional[Node] = None
@dataclass
class IfStatement(Node):
    condition: Optional[Node] = None
    then_body: List[Node] = field(default_factory=list)
    elseif_clauses: List[tuple] = field(default_factory=list)
    else_body: Optional[List[Node]] = None
@dataclass
class WhileStatement(Node): condition: Optional[Node] = None; body: List[Node] = field(default_factory=list)
@dataclass
class ForCollectionStatement(Node): var_names: List[str] = field(default_factory=list); iterable: Optional[Node] = None; body: List[Node] = field(default_factory=list)
@dataclass
class ForNumericStatement(Node): var_name: str = ""; start: Optional[Node] = None; end: Optional[Node] = None; step: Optional[Node] = None; body: List[Node] = field(default_factory=list)
@dataclass
class BreakStatement(Node): pass
@dataclass
class ContinueStatement(Node): pass
@dataclass
class ReturnStatement(Node): value: Optional[Node] = None
@dataclass
class FunctionDef(Node):
    name: str = ""
    params: List[str] = field(default_factory=list)
    param_defaults: dict = field(default_factory=dict)
    star_param: Optional[str] = None
    double_star_param: Optional[str] = None
    body: List[Node] = field(default_factory=list)
    is_async: bool = False
@dataclass
class ClassDef(Node):
    name: str = ""
    parents: List[Node] = field(default_factory=list)
    methods: List[FunctionDef] = field(default_factory=list)
    class_assignments: List[tuple] = field(default_factory=list)
@dataclass
class SwitchStatement(Node): expr: Optional[Node] = None; cases: List[tuple] = field(default_factory=list); default_body: Optional[List[Node]] = None
@dataclass
class CaseValueList(Node): values: List[Node] = field(default_factory=list)
@dataclass
class CaseRange(Node): start: Optional[Node] = None; end: Optional[Node] = None
@dataclass
class TryStatement(Node): try_body: List[Node] = field(default_factory=list); catch_clauses: List[tuple] = field(default_factory=list); finally_body: Optional[List[Node]] = None
@dataclass
class RaiseStatement(Node): exception_expr: Optional[Node] = None
@dataclass
class ImportStatement(Node): module_path: str = ""; alias: Optional[str] = None
@dataclass
class FromImportStatement(Node): module_path: str = ""; names: List[tuple] = field(default_factory=list)
@dataclass
class AssertStatement(Node):
    expr: Optional[Node] = None
    msg: Optional[Node] = None
@dataclass
class PassStatement(Node): pass
@dataclass
class AwaitExpr(Node): expr: Optional[Node] = None

# ==================== OBJECTS ====================
class ModuleProxy:
    """Binds 'a' in `IMPORT a.b` to a namespace exposing .b as attribute."""
    __slots__ = ('_prefix', '_children', '_root')
    def __init__(self, prefix, root=None):
        self._prefix = prefix
        self._children = {}
        self._root = root if root is not None else prefix
    def __repr__(self):
        return f"<PyBASICModuleProxy {self._prefix}>"
    def __getattr__(self, name):
        if name in self._children:
            return self._children[name]
        full = self._prefix + "." + name
        try:
            import importlib
            mod = importlib.import_module(full)
            self._children[name] = mod
            return mod
        except ImportError:
            pass
        try:
            import importlib
            root_mod = importlib.import_module(self._root)
            val = getattr(root_mod, name)
            self._children[name] = val
            return val
        except (ImportError, AttributeError):
            raise AttributeError(f"module '{self._prefix}' has no attribute '{name}'")

class PyLuaFunction:
    __slots__ = ('name', 'params', 'param_defaults', 'star_param', 'double_star_param',
                 'body', 'env', '_evaluator', 'is_async', '_extra_attrs')
    def __init__(self, name, params, param_defaults, star_param, double_star_param, body, env):
        self.name = name; self.params = params; self.param_defaults = param_defaults
        self.star_param = star_param; self.double_star_param = double_star_param
        self.body = body; self.env = env; self._evaluator = None
        self.is_async = False
        self._extra_attrs = {}
    def __call__(self, *args, **kwargs):
        if self._evaluator is None:
            raise RuntimeError(f"PyBASICFunction '{self.name}' called before evaluator attached")
        return self._evaluator._call_pylua_function(self, list(args), dict(kwargs), self.env)
    def __setattr__(self, name, value):
        if name in self.__slots__:
            object.__setattr__(self, name, value)
        else:
            self._extra_attrs[name] = value
    def __getattr__(self, name):
        try:
            extra = object.__getattribute__(self, '_extra_attrs')
            if name in extra:
                return extra[name]
        except AttributeError:
            pass
        raise AttributeError(f"PyBASICFunction '{self.name}' has no attribute '{name}'")
    def __repr__(self): return f"<PyBASICFunction {self.name}>"

class PyLuaClass:
    __slots__ = ('name', 'parents', 'methods', '_evaluator', '_mro')
    def __init__(self, name, parents=None):
        self.name = name
        self.parents = parents if parents is not None else []
        self.methods = {}
        self._evaluator = None
        self._mro = None
    def compute_mro(self):
        if self._mro is not None:
            return self._mro
        result = [self]
        parent_mros = []
        for parent in self.parents:
            if isinstance(parent, PyLuaClass):
                parent_mros.append(list(parent.compute_mro()))
        parent_mros.append(list(self.parents))
        merged = self._c3_merge(parent_mros)
        result.extend(merged)
        self._mro = result
        return result
    @staticmethod
    def _c3_merge(seqs):
        result = []
        seqs = [list(s) for s in seqs if s]
        while seqs:
            head = None
            for seq in seqs:
                candidate = seq[0]
                if not any(candidate in s[1:] for s in seqs):
                    head = candidate
                    break
            if head is None:
                raise TypeError("Cannot create consistent MRO")
            result.append(head)
            new_seqs = []
            for seq in seqs:
                if seq and seq[0] is head:
                    seq = seq[1:]
                if seq:
                    new_seqs.append(seq)
            seqs = new_seqs
        return result
    def get_method(self, name):
        # Return only callable method entries. Class-level data
        # attributes (e.g. host = "localhost") also live in cls.methods
        # but must not be returned here (caller treats the result as a
        # PyLuaFunction and reads .name).
        for cls in self.compute_mro():
            if name in cls.methods:
                val = cls.methods[name]
                if isinstance(val, PyLuaFunction):
                    return val
        return None
    def __call__(self, *args, **kwargs):
        if self._evaluator is None:
            raise RuntimeError(f"PyBASICClass '{self.name}' has no evaluator")
        return self._evaluator._instantiate_class(self, list(args), dict(kwargs), self._evaluator.global_env)
    def __setattr__(self, name, value):
        if name in ('name', 'parents', 'methods', '_evaluator', '_mro'):
            object.__setattr__(self, name, value)
        else:
            self.methods[name] = value
    def __getattr__(self, name):
        try:
            methods = object.__getattribute__(self, 'methods')
            if name in methods:
                return methods[name]
        except AttributeError:
            pass
        raise AttributeError(f"PyBASICClass '{self.name}' has no attribute '{name}'")
    def __repr__(self): return f"<PyBASICClass {self.name}>"

class PyLuaModule:
    __slots__ = ('name', 'attributes')
    def __init__(self, name, attributes): self.name = name; self.attributes = attributes
    def __repr__(self): return f"<PyBASICModule '{self.name}'>"

class PyLuaInstance:
    __slots__ = ('class_', 'attributes', '_py_object')
    _SLOT_NAMES = frozenset(('class_', 'attributes', '_py_object'))
    def __init__(self, cls):
        self.class_ = cls; self.attributes = {}; self._py_object = None
    def __setattr__(self, name, value):
        if name in self._SLOT_NAMES:
            object.__setattr__(self, name, value)
        else:
            self.attributes[name] = value
    def __getattr__(self, name):
        # Dunder names are never resolved as BASIC-source attribute names here,
        # but Python-side interop still reaches dunder methods via _dispatch_dunder
        # (called by Python dunders like __len__). Direct Python getattr(inst, '__x__')
        # is intentionally refused so BASIC classes cannot expose dunder surface.
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        try:
            attrs = object.__getattribute__(self, 'attributes')
        except AttributeError:
            raise AttributeError(name)
        if name in attrs:
            val = attrs[name]
            if isinstance(val, PyLuaFunction):
                return BoundMethod(val, self)
            return val
        cls = object.__getattribute__(self, 'class_')
        method = cls.get_method(name)
        if method:
            return BoundMethod(method, self)
        py_obj = object.__getattribute__(self, '_py_object')
        if py_obj is not None:
            return getattr(py_obj, name)
        raise AttributeError(f"'{cls.name}' object has no attribute '{name}'")
    def set_member(self, name, value): self.attributes[name] = value
    def __repr__(self):
        if self._py_object is not None: return repr(self._py_object)
        return f"<PyBASICInstance of {self.class_.name}>"
    # --- Dunder dispatch for Python-side interop only ---
    def _dispatch_dunder(self, name, args=None, kwargs=None):
        method = self.class_.get_method(name)
        if method is None:
            return (False, None)
        evaluator = method._evaluator
        result = evaluator._call_pylua_function(
            method, args or [], kwargs or {}, method.env, instance=self)
        return (True, result)
    def __len__(self):
        if self._py_object is not None: return len(self._py_object)
        raise TypeError(f"object of type '{self.class_.name}' has no len()")
    def __iter__(self):
        if self._py_object is not None: return iter(self._py_object)
        raise TypeError(f"'{self.class_.name}' object is not iterable")
    def __next__(self):
        if self._py_object is not None and hasattr(self._py_object, '__next__'):
            return next(self._py_object)
        raise TypeError(f"'{self.class_.name}' object is not an iterator")
    def __getitem__(self, key):
        if self._py_object is not None: return self._py_object[key]
        raise TypeError(f"'{self.class_.name}' object is not subscriptable")
    def __setitem__(self, key, value):
        if self._py_object is not None:
            self._py_object[key] = value; return
        raise TypeError(f"'{self.class_.name}' object does not support item assignment")
    def __contains__(self, item):
        if self._py_object is not None: return item in self._py_object
        return item in self.attributes
    def __eq__(self, other):
        if self._py_object is not None: return self._py_object == other
        return self is other
    def __ne__(self, other):
        return not self.__eq__(other)
    def __lt__(self, other):
        if self._py_object is not None: return self._py_object < other
        return NotImplemented
    def __le__(self, other):
        if self._py_object is not None: return self._py_object <= other
        return NotImplemented
    def __gt__(self, other):
        if self._py_object is not None: return self._py_object > other
        return NotImplemented
    def __ge__(self, other):
        if self._py_object is not None: return self._py_object >= other
        return NotImplemented
    def __hash__(self):
        if self._py_object is not None: return hash(self._py_object)
        return id(self)
    def __str__(self):
        if self._py_object is not None: return str(self._py_object)
        return f"<{self.class_.name}>"
    def __bool__(self):
        if self._py_object is not None: return bool(self._py_object)
        return True
    def __call__(self, *args, **kwargs):
        if self._py_object is not None: return self._py_object(*args, **kwargs)
        raise TypeError(f"'{self.class_.name}' object is not callable")
    def __add__(self, other):
        if self._py_object is not None: return self._py_object + other
        return NotImplemented
    def __radd__(self, other):
        if self._py_object is not None: return other + self._py_object
        return NotImplemented
    def __sub__(self, other):
        if self._py_object is not None: return self._py_object - other
        return NotImplemented
    def __mul__(self, other):
        if self._py_object is not None: return self._py_object * other
        return NotImplemented
    def __rmul__(self, other):
        if self._py_object is not None: return other * self._py_object
        return NotImplemented
    def __truediv__(self, other):
        if self._py_object is not None: return self._py_object / other
        return NotImplemented
    def __floordiv__(self, other):
        if self._py_object is not None: return self._py_object // other
        return NotImplemented
    def __mod__(self, other):
        if self._py_object is not None: return self._py_object % other
        return NotImplemented
    def __pow__(self, other):
        if self._py_object is not None: return self._py_object ** other
        return NotImplemented
    def __neg__(self):
        if self._py_object is not None: return -self._py_object
        raise TypeError(f"bad operand type for unary -: '{self.class_.name}'")
    def __pos__(self):
        if self._py_object is not None: return +self._py_object
        raise TypeError(f"bad operand type for unary +: '{self.class_.name}'")
    def __int__(self):
        if self._py_object is not None: return int(self._py_object)
        raise TypeError(f"int() argument must be a number or string, not '{self.class_.name}'")
    def __float__(self):
        if self._py_object is not None: return float(self._py_object)
        raise TypeError(f"float() argument must be a number or string, not '{self.class_.name}'")
    def __format__(self, spec):
        if self._py_object is not None: return format(self._py_object, spec)
        return str(self)

class BoundMethod:
    __slots__ = ('func', 'instance', 'owner_class')
    def __init__(self, func, instance, owner_class=None):
        self.func = func; self.instance = instance; self.owner_class = owner_class
    def __call__(self, *args, **kwargs):
        evaluator = self.func._evaluator
        this_class = self.owner_class
        if this_class is None:
            for cls in self.instance.class_.compute_mro():
                if cls.methods.get(self.func.name) is self.func:
                    this_class = cls; break
        return evaluator._call_pylua_function(
            self.func, list(args), dict(kwargs),
            self.func.env, instance=self.instance, this_class=this_class)
    def __repr__(self): return f"<BoundMethod {self.func.name}>"

class SuperProxy:
    __slots__ = ('instance', 'start_class')
    def __init__(self, instance, start_class=None):
        self.instance = instance
        self.start_class = start_class if start_class is not None else (
            instance.class_.parents[0] if instance.class_.parents else None)
    def __repr__(self): return f"<super of {self.instance.class_.name}>"

class ClassMethod:
    __slots__ = ('func', 'cls')
    def __init__(self, func, cls): self.func = func; self.cls = cls
    def __call__(self, *args, **kwargs):
        evaluator = self.cls._evaluator
        if self.func.name == 'new':
            return evaluator._instantiate_class(self.cls, list(args), dict(kwargs), evaluator.global_env)
        return evaluator._call_pylua_function(self.func, list(args), dict(kwargs), self.func.env)
    def __repr__(self): return f"<ClassMethod {self.func.name} of {self.cls.name}>"

class Environment:
    __slots__ = ('parent', 'variables', '_read_names')
    def __init__(self, parent=None):
        self.parent = parent
        self.variables = {}
        self._read_names = set()
    @property
    def vars(self): return self.variables
    @vars.setter
    def vars(self, value): self.variables = value
    def get(self, name):
        env = self
        while env is not None:
            v = env.variables
            if name in v:
                # Mark as read in the *current* frame (so a later assignment
                # in the same frame promotes to the enclosing one — Python
                # nonlocal inference).
                self._read_names.add(name)
                return v[name]
            env = env.parent
        raise NameError(f"undefined variable: {name}")
    def has(self, name):
        env = self
        while env is not None:
            if name in env.variables: return True
            env = env.parent
        return False
    def define(self, name, value):
        # Update an enclosing frame if the name was previously READ in
        # this frame (closure write-through). Otherwise create a local.
        # A name already bound in THIS frame stays local — the write-
        # through must not leave a stale local binding behind.
        if name in self.variables:
            self.variables[name] = value
            return
        if name in self._read_names:
            env = self.parent
            while env is not None:
                if name in env.variables:
                    env.variables[name] = value
                    return
                env = env.parent
        self.variables[name] = value
    def define_global(self, name, value):
        env = self; parent = env.parent
        while parent is not None: env = parent; parent = parent.parent
        env.variables[name] = value

class BreakSignal(Exception): pass
class ContinueSignal(Exception): pass
class ReturnSignal(Exception):
    __slots__ = ('value',)
    def __init__(self, value=None): self.value = value

# ==================== EXCEPTIONS ====================
class PyLuaException(Exception):
    def __init__(self, message, type_name="PyBASICException", line=None, col=None):
        super().__init__(message)
        self.message = message; self.type_name = type_name
        self.line = line; self.col = col

class ValueError_(ValueError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        ValueError.__init__(self, message)
        PyLuaException.__init__(self, message, "ValueError", line, col)

class TypeError_(TypeError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        TypeError.__init__(self, message)
        PyLuaException.__init__(self, message, "TypeError", line, col)

class IndexError_(IndexError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        IndexError.__init__(self, message)
        PyLuaException.__init__(self, message, "IndexError", line, col)

class KeyError_(KeyError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        KeyError.__init__(self, message)
        PyLuaException.__init__(self, message, "KeyError", line, col)

class NameError_(NameError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        NameError.__init__(self, message)
        PyLuaException.__init__(self, message, "NameError", line, col)

class ZeroDivisionError_(ZeroDivisionError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        ZeroDivisionError.__init__(self, message)
        PyLuaException.__init__(self, message, "ZeroDivisionError", line, col)

class RuntimeError_(RuntimeError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        RuntimeError.__init__(self, message)
        PyLuaException.__init__(self, message, "RuntimeError", line, col)

class ImportError_(ImportError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        ImportError.__init__(self, message)
        PyLuaException.__init__(self, message, "ImportError", line, col)

class AttributeError_(AttributeError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        AttributeError.__init__(self, message)
        PyLuaException.__init__(self, message, "AttributeError", line, col)

class StopIteration_(StopIteration, PyLuaException):
    def __init__(self, message="", line=None, col=None):
        StopIteration.__init__(self, message)
        PyLuaException.__init__(self, message, "StopIteration", line, col)

class FileNotFoundError_(FileNotFoundError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        FileNotFoundError.__init__(self, message)
        PyLuaException.__init__(self, message, "FileNotFoundError", line, col)

class OSError_(OSError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        OSError.__init__(self, message)
        PyLuaException.__init__(self, message, "OSError", line, col)

class NotImplementedError_(NotImplementedError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        NotImplementedError.__init__(self, message)
        PyLuaException.__init__(self, message, "NotImplementedError", line, col)

class OverflowError_(OverflowError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        OverflowError.__init__(self, message)
        PyLuaException.__init__(self, message, "OverflowError", line, col)

class AssertionError_(AssertionError, PyLuaException):
    def __init__(self, message, line=None, col=None):
        AssertionError.__init__(self, message)
        PyLuaException.__init__(self, message, "AssertionError", line, col)

EXCEPTION_TYPES = {
    'ValueError': ValueError_, 'TypeError': TypeError_, 'IndexError': IndexError_,
    'KeyError': KeyError_, 'NameError': NameError_, 'ZeroDivisionError': ZeroDivisionError_,
    'RuntimeError': RuntimeError_, 'ImportError': ImportError_, 'PyBASICException': PyLuaException,
    'AttributeError': AttributeError_, 'StopIteration': StopIteration_,
    'FileNotFoundError': FileNotFoundError_, 'OSError': OSError_,
    'NotImplementedError': NotImplementedError_, 'OverflowError': OverflowError_,
    'AssertionError': AssertionError_,
}

def report_error(err_type, message, line=None, col=None, file=None,
                 source=None, filename=None, call_stack=None, exception=None):
    text = _format_error_context(err_type, message, line, col,
                                 source=source, filename=filename,
                                 call_stack=call_stack, exception=exception)
    if _error_display_mode == 'wx':
        _show_wx_error(text)
    else:
        out = file if file is not None else sys.stderr
        print(text, file=out)

# ==================== ERROR REPORTING ====================
_error_display_mode = 'cli'

def set_error_display_mode(mode):
    global _error_display_mode
    _error_display_mode = mode if mode in ('cli', 'wx') else 'cli'

def get_error_display_mode():
    return _error_display_mode

def _get_source_line(source, line):
    if not source or line is None or line < 1:
        return None
    lines = source.splitlines()
    if 1 <= line <= len(lines):
        return lines[line - 1]
    return None

def _format_caret(col, line_text):
    if col is None or col < 1:
        return None
    target = col - 1
    expanded = []
    visual = 0
    for ch in line_text:
        if visual >= target:
            break
        if ch == '\t':
            step = 8 - (visual % 8)
            expanded.append(' ' * step)
            visual += step
        else:
            expanded.append(ch)
            visual += 1
    prefix = ''.join(expanded)
    return prefix + '^'

_ERROR_CODES = {
    'SyntaxError': 'E1000',
    'RuntimeError': 'E2100', 'TypeError': 'E2101', 'ValueError': 'E2102',
    'NameError': 'E2103', 'IndexError': 'E2104', 'KeyError': 'E2105',
    'ZeroDivisionError': 'E2106', 'ImportError': 'E2107',
    'AttributeError': 'E2108', 'OSError': 'E2109',
    'FileNotFoundError': 'E2110', 'StopIteration': 'E2111',
    'OverflowError': 'E2112', 'NotImplementedError': 'E2113',
    'AssertionError': 'E2114', 'Exception': 'E2100',
}


def _error_code(err_type, exception=None):
    code = getattr(exception, 'error_code', None)
    if code:
        return code
    return _ERROR_CODES.get(err_type, 'E2100')


def _format_error_context(err_type, message, line=None, col=None,
                          source=None, filename=None, call_stack=None,
                          exception=None):
    parts = []
    if line is not None:
        loc_file = filename if filename else "<stdin>"
        if col is not None:
            parts.append(f'  File "{loc_file}", line {line}, col {col}')
        else:
            parts.append(f'  File "{loc_file}", line {line}')
        if source:
            line_text = _get_source_line(source, line)
            if line_text is not None:
                parts.append('    ' + line_text)
                caret = _format_caret(col, line_text)
                if caret:
                    parts.append('    ' + caret)
    parts.append(f"[{_error_code(err_type, exception)}] {err_type}: {message}")
    if call_stack:
        parts.append("")
        parts.append("Traceback (most recent call last):")
        for frame in call_stack:
            f_name = frame.get('name', '<unknown>')
            f_file = frame.get('filename', '<stdin>')
            f_line = frame.get('line', 0)
            parts.append(f'  File "{f_file}", line {f_line}, in {f_name}')
        parts.append(f"{err_type}: {message}")
    _expected_types = (PyLuaException, LexerError, ParseError)
    if exception is not None and not call_stack and not isinstance(exception, _expected_types):
        try:
            import traceback as _tb
            tb_text = ''.join(_tb.format_exception(type(exception),
                                                    exception,
                                                    exception.__traceback__))
            tb_lines = tb_text.rstrip().splitlines()
            if tb_lines:
                parts.append("")
                parts.append("Python traceback (most recent call last):")
                for tl in tb_lines[:-1]:
                    parts.append(tl)
        except Exception:
            pass
    return "\n".join(parts)

def _show_wx_error(text):
    try:
        import wx
    except ImportError:
        print(text, file=sys.stderr)
        return
    try:
        app = wx.App(False)
        app.SetExitOnFrameDelete(True)
        frame = wx.Frame(None, title="PyBASIC Error", size=(720, 460))
        panel = wx.Panel(frame)
        sizer = wx.BoxSizer(wx.VERTICAL)
        info = wx.StaticText(panel, label="An error occurred while running the script:")
        sizer.Add(info, 0, wx.ALL | wx.EXPAND, 8)
        text_ctrl = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY
                                | wx.TE_RICH | wx.TE_DONTWRAP)
        text_ctrl.SetValue(text)
        text_ctrl.SetFocus()
        text_ctrl.SelectAll()
        monospace = wx.Font(10, wx.FONTFAMILY_MODERN, wx.FONTSTYLE_NORMAL,
                            wx.FONTWEIGHT_NORMAL)
        text_ctrl.SetFont(monospace)
        sizer.Add(text_ctrl, 1, wx.ALL | wx.EXPAND, 8)
        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        copy_btn = wx.Button(panel, label="Copy to Clipboard")
        close_btn = wx.Button(panel, label="Close")

        def on_copy(event):
            if wx.TheClipboard.Open():
                wx.TheClipboard.SetData(wx.TextDataObject(text))
                wx.TheClipboard.Close()
                copy_btn.SetLabel("Copied!")
            else:
                wx.MessageBox("Could not open the clipboard.", "Error",
                              wx.ICON_ERROR)

        def on_close(event):
            frame.Close()

        copy_btn.Bind(wx.EVT_BUTTON, on_copy)
        close_btn.Bind(wx.EVT_BUTTON, on_close)
        btn_sizer.Add(copy_btn, 0, wx.RIGHT, 8)
        btn_sizer.Add(close_btn, 0)
        sizer.Add(btn_sizer, 0, wx.ALIGN_RIGHT | wx.ALL, 8)
        panel.SetSizer(sizer)
        frame.Centre()
        frame.Show(True)
        app.MainLoop()
    except Exception as e:
        print(text, file=sys.stderr)
        print(f"\n(PyBASIC: could not show wx error window: {e})", file=sys.stderr)

# ==================== LEXER ====================
class LexerError(Exception):
    __slots__ = ('message', 'line', 'col')
    def __init__(self, message, line, col): self.message = message; self.line = line; self.col = col
    def __str__(self): return f"PyBASICSyntaxError: {self.message}\n  Line {self.line}, Col {self.col}"

_SINGLE_CHAR_TOKENS = {
    '+': TokenType.PLUS, '-': TokenType.MINUS, '*': TokenType.STAR,
    '/': TokenType.SLASH, '%': TokenType.MOD, '=': TokenType.EQ,
    '<': TokenType.LT, '>': TokenType.GT, '(': TokenType.LPAREN,
    ')': TokenType.RPAREN, '[': TokenType.LBRACKET, ']': TokenType.RBRACKET,
    '{': TokenType.LBRACE, '}': TokenType.RBRACE, ',': TokenType.COMMA,
    '.': TokenType.DOT, ':': TokenType.COLON, '|': TokenType.BITWISE_OR,
    '@': TokenType.MATMUL,
}
_OPEN_BRACKETS = {TokenType.LPAREN, TokenType.LBRACKET, TokenType.LBRACE}
_CLOSE_BRACKETS = {TokenType.RPAREN, TokenType.RBRACKET, TokenType.RBRACE}

class Lexer:
    __slots__ = ('source', 'filename', 'pos', 'line', 'col', 'tokens', 'bracket_depth')
    def __init__(self, source, filename="<stdin>"):
        self.source = source; self.filename = filename; self.pos = 0; self.line = 1; self.col = 1
        self.tokens = []; self.bracket_depth = 0
    def peek(self, offset=0):
        idx = self.pos + offset
        return self.source[idx] if idx < len(self.source) else '\0'
    def advance(self):
        ch = self.source[self.pos]; self.pos += 1
        if ch == '\n': self.line += 1; self.col = 1
        else: self.col += 1
        return ch
    def skip_whitespace_and_comments(self):
        source = self.source; n = len(source); pos = self.pos
        while pos < n:
            ch = source[pos]
            if ch in ' \t\r': pos += 1; self.col += 1
            elif ch == '#':
                nl = source.find('\n', pos)
                if nl == -1: self.pos = n; self.col += (n - pos); return
                self.col += (nl - pos); pos = nl
            else: break
        self.pos = pos
    def read_string(self, quote_char):
        start_line = self.line; start_col = self.col; self.advance()
        parts = []; current_literal = ""; source = self.source; n = len(source)
        closed = False
        while self.pos < n:
            ch = source[self.pos]
            if ch == '\\':
                self.advance()
                if self.pos >= n: break
                next_ch = source[self.pos]
                if next_ch == 'n': current_literal += '\n'; self.advance()
                elif next_ch == 't': current_literal += '\t'; self.advance()
                elif next_ch == '\\': current_literal += '\\'; self.advance()
                elif next_ch == '$': current_literal += '$'; self.advance()
                elif next_ch == quote_char: current_literal += quote_char; self.advance()
                elif next_ch == '{':
                    current_literal += '${'; self.advance()
                    depth = 1
                    while self.pos < n and depth > 0:
                        c = source[self.pos]
                        if c == '{': depth += 1
                        elif c == '}': depth -= 1
                        current_literal += self.advance()
                else: current_literal += next_ch; self.advance()
            elif ch == '$' and self.peek(1) == '{':
                # Scan for matching '}' but stop at the string's closing quote
                # or a newline. If we hit either, treat '${' as literal text
                # instead of swallowing the rest of the file.
                save_pos = self.pos; save_line = self.line; save_col = self.col
                if current_literal: parts.append(('literal', current_literal)); current_literal = ""
                self.advance(); self.advance()
                expr_str = ""; brace_count = 1; ok = True
                while self.pos < n and brace_count > 0:
                    c = source[self.pos]
                    if c == quote_char or c == '\n':
                        ok = False; break
                    if c == '{': brace_count += 1
                    elif c == '}':
                        brace_count -= 1
                        if brace_count == 0: self.advance(); break
                    expr_str += self.advance()
                if not ok or brace_count != 0:
                    self.pos = save_pos; self.line = save_line; self.col = save_col
                    current_literal += self.advance()
                    current_literal += self.advance()
                else:
                    parts.append(('interp', expr_str.strip()))
            elif ch == quote_char: closed = True; self.advance(); break
            elif ch == '\n': raise LexerError("Unterminated string", start_line, start_col)
            else: current_literal += self.advance()
        if not closed and quote_char == "'":
            raise LexerError("Unterminated string", start_line, start_col)
        if current_literal: parts.append(('literal', current_literal))
        return parts
    def read_raw_string(self, quote_char):
        start_line = self.line; start_col = self.col; self.advance()
        current_literal = ""; source = self.source; n = len(source)
        while self.pos < n:
            ch = source[self.pos]
            if ch == quote_char: self.advance(); break
            elif ch == '\n': raise LexerError("Unterminated raw string", start_line, start_col)
            else: current_literal += self.advance()
        return [('literal', current_literal)]
    def read_raw_multiline_string(self):
        self.advance(); self.advance(); self.advance()
        current_literal = ""; source = self.source; n = len(source); q = '"'
        while self.pos < n:
            if (source[self.pos] == q and self.pos + 2 < n and source[self.pos+1] == q and source[self.pos+2] == q):
                self.advance(); self.advance(); self.advance(); break
            current_literal += self.advance()
        return [('literal', current_literal)]
    def read_multiline_string(self):
        start_line = self.line; start_col = self.col
        self.advance(); self.advance(); self.advance()
        parts = []; current_literal = ""; source = self.source; n = len(source)
        while self.pos < n:
            if (source[self.pos] == '"' and self.pos + 2 < n and source[self.pos+1] == '"' and source[self.pos+2] == '"'):
                self.advance(); self.advance(); self.advance(); break
            ch = source[self.pos]
            if ch == '\\':
                self.advance()
                if self.pos >= n: break
                next_ch = source[self.pos]
                if next_ch == 'n': current_literal += '\n'; self.advance()
                elif next_ch == 't': current_literal += '\t'; self.advance()
                elif next_ch == '\\': current_literal += '\\'; self.advance()
                elif next_ch == '$': current_literal += '$'; self.advance()
                elif next_ch == '"': current_literal += '"'; self.advance()
                elif next_ch == '{':
                    current_literal += '${'; self.advance()
                    depth = 1
                    while self.pos < n and depth > 0:
                        c = source[self.pos]
                        if c == '{': depth += 1
                        elif c == '}': depth -= 1
                        current_literal += self.advance()
                else: current_literal += next_ch; self.advance()
            elif ch == '$' and self.peek(1) == '{':
                # Same fix as read_string, but multiline strings may span
                # newlines, so only the closing triple-quote is a stop.
                save_pos = self.pos; save_line = self.line; save_col = self.col
                if current_literal: parts.append(('literal', current_literal)); current_literal = ""
                self.advance(); self.advance()
                expr_str = ""; brace_count = 1; ok = True
                while self.pos < n and brace_count > 0:
                    if (source[self.pos] == '"' and self.pos + 2 < n
                            and source[self.pos+1] == '"'
                            and source[self.pos+2] == '"'):
                        ok = False; break
                    c = source[self.pos]
                    if c == '{': brace_count += 1
                    elif c == '}':
                        brace_count -= 1
                        if brace_count == 0: self.advance(); break
                    expr_str += self.advance()
                if not ok or brace_count != 0:
                    self.pos = save_pos; self.line = save_line; self.col = save_col
                    current_literal += self.advance()
                    current_literal += self.advance()
                else:
                    parts.append(('interp', expr_str.strip()))
            else: current_literal += self.advance()
        if current_literal: parts.append(('literal', current_literal))
        return parts

    # ---------------- PyBASIC helpers ----------------
    def _strip_line_comments(self):
        source = self.source
        n = len(source)
        if 'rem' not in source.lower():
            return
        out = list(source)
        in_string = None
        i = 0
        while i < n:
            ch = source[i]
            if in_string is None:
                if ch == '"':
                    if (i + 2 < n and source[i+1] == '"' and source[i+2] == '"'):
                        in_string = '"""'
                        i += 3
                        continue
                    in_string = '"'
                    i += 1
                    continue
                if ch == "'":
                    in_string = "'"
                    i += 1
                    continue
            elif in_string == '"""':
                if (ch == '"' and i + 2 < n
                        and source[i+1] == '"' and source[i+2] == '"'):
                    in_string = None
                    i += 3
                    continue
                i += 1
                continue
            else:
                if ch == '\\':
                    i += 2
                    continue
                if ch == in_string:
                    in_string = None
                    i += 1
                    continue
                i += 1
                continue
            if ((ch == 'R' or ch == 'r') and i + 2 < n
                    and (source[i+1] == 'E' or source[i+1] == 'e')
                    and (source[i+2] == 'M' or source[i+2] == 'm')):
                prev_ch = source[i-1] if i > 0 else ''
                prev_ok = (prev_ch == '') or not (prev_ch.isalnum() or prev_ch == '_')
                nxt_idx = i + 3
                nxt_ch = source[nxt_idx] if nxt_idx < n else ''
                next_ok = (nxt_ch == '') or not (nxt_ch.isalnum() or nxt_ch == '_')
                if prev_ok and next_ok:
                    k = i
                    while k < n and source[k] != '\n':
                        out[k] = ' '
                        k += 1
                    i = k
                    continue
            i += 1
        new_source = ''.join(out)
        if new_source != source:
            self.source = new_source

    def _remap_identifier(self, ident):
        """Map an ALL-CAPS identifier to (TokenType, origin_tag) or None.
        Lowercase/mixed-case identifiers are never remapped."""
        if ident != ident.upper():
            return None
        lower = ident.lower()
        canonical = BASIC_ALIASES.get(lower)
        if canonical is None:
            return None
        origin = None
        if lower == 'next':
            origin = 'next'
        elif lower == 'exit':
            origin = 'exit'
        elif lower == 'select':
            origin = 'select'
        return (KEYWORDS[canonical], origin)

    def _coalesce_basic(self, tokens):
        TT = TokenType
        out = []
        i = 0
        n = len(tokens)
        while i < n:
            tok = tokens[i]
            if i + 1 < n:
                nxt = tokens[i + 1]
                same_line = tok.line == nxt.line

                if tok.tok_type == TT.ELSE and nxt.tok_type == TT.IF and same_line:
                    out.append(Token(TT.ELSEIF, 'elseif', tok.line, tok.col))
                    i += 2
                    continue

                if (tok.tok_type == TT.END and same_line
                        and nxt.tok_type in (TT.IF, TT.WHILE, TT.FOR, TT.SUB,
                                             TT.SWITCH, TT.TRY, TT.CLASS,
                                             TT.CASE)):
                    out.append(tok)
                    i += 2
                    continue

                if (tok.tok_type == TT.SWITCH
                        and getattr(tok, '_basic_select', False)
                        and nxt.tok_type == TT.CASE and same_line):
                    out.append(tok)
                    i += 2
                    continue

                if tok.tok_type == TT.CASE and nxt.tok_type == TT.ELSE and same_line:
                    out.append(Token(TT.DEFAULT, 'default', tok.line, tok.col))
                    i += 2
                    continue

                if (tok.tok_type == TT.BREAK
                        and getattr(tok, '_basic_exit', False)
                        and nxt.tok_type in (TT.FOR, TT.WHILE, TT.DO) and same_line):
                    out.append(tok)
                    i += 2
                    continue

                if (tok.tok_type == TT.BREAK
                        and getattr(tok, '_basic_exit', False)
                        and nxt.tok_type == TT.SUB and same_line):
                    out.append(Token(TT.RETURN, 'return', tok.line, tok.col))
                    i += 2
                    continue

                if (tok.tok_type == TT.END
                        and getattr(tok, '_basic_next', False)
                        and nxt.tok_type == TT.IDENTIFIER and same_line):
                    out.append(tok)
                    i += 2
                    continue

            out.append(tok)
            i += 1
        return out

    def tokenize(self):
        self._strip_line_comments()
        self.tokens = []; tokens = self.tokens; source = self.source; n = len(source)
        while self.pos < n:
            self.skip_whitespace_and_comments()
            if self.pos >= n: break
            ch = source[self.pos]; line = self.line; col = self.col
            if ch == '\n':
                self.advance()
                if self.bracket_depth == 0: tokens.append(Token(TokenType.NEWLINE, '\n', line, col))
                continue
            if ch.isdigit():
                start = self.pos; is_float = False
                while self.pos < n:
                    c = source[self.pos]
                    if c.isdigit(): self.pos += 1; self.col += 1
                    elif c == '.':
                        nxt = source[self.pos+1] if self.pos+1 < n else '\0'
                        if nxt == '.' or nxt == '\0' or not nxt.isdigit(): break
                        is_float = True; self.pos += 1; self.col += 1
                    else: break
                if self.pos < n and source[self.pos] in 'eE':
                    is_float = True; self.pos += 1; self.col += 1
                    if self.pos < n and source[self.pos] in '+-': self.pos += 1; self.col += 1
                    while self.pos < n and source[self.pos].isdigit(): self.pos += 1; self.col += 1
                num_str = source[start:self.pos]
                if is_float: tokens.append(Token(TokenType.FLOAT, float(num_str), line, col))
                else: tokens.append(Token(TokenType.INTEGER, int(num_str), line, col))
                continue
            if ch == '"' or ch == "'":
                is_raw = False
                r_tok = None
                if (tokens and tokens[-1].tok_type == TokenType.IDENTIFIER and tokens[-1].value == 'r'):
                    is_raw = True; r_tok = tokens.pop()
                if ch == '"' and self.peek(1) == '"' and self.peek(2) == '"':
                    if is_raw: parts = self.read_raw_multiline_string()
                    else: parts = self.read_multiline_string()
                    tokens.append(Token(TokenType.MULTILINE_STRING, parts, line, col))
                else:
                    try:
                        if is_raw: parts = self.read_raw_string(ch)
                        else: parts = self.read_string(ch)
                    except LexerError as e:
                        # An unterminated single-quoted "string" is an
                        # apostrophe comment — skip the rest of the line.
                        if ch == "'" and e.message == "Unterminated string":
                            if r_tok is not None: tokens.append(r_tok)
                            while self.pos < n and source[self.pos] != '\n':
                                self.advance()
                            continue
                        raise
                    tokens.append(Token(TokenType.STRING, parts, line, col))
                continue
            if ch.isalpha() or ch == '_':
                start = self.pos
                while self.pos < n:
                    c = source[self.pos]
                    if c.isalnum() or c == '_': self.pos += 1; self.col += 1
                    else: break
                ident = source[start:self.pos]
                # PyBASIC: keywords ONLY via ALL-CAPS BASIC_ALIASES lookup.
                token_type = None
                origin = None
                remapped = self._remap_identifier(ident)
                if remapped is not None:
                    lowered = ident.lower()
                    if lowered == 'next':
                        nxt_ch = source[self.pos:self.pos+1]
                        at_start = (not tokens
                                    or tokens[-1].tok_type in _STATEMENT_START_TOKENS)
                        if nxt_ch == '(' or not at_start:
                            remapped = None
                    if remapped is not None:
                        token_type, origin = remapped
                if token_type is None:
                    token_type = TokenType.IDENTIFIER
                tok = Token(token_type, ident, line, col)
                if origin == 'next':
                    tok._basic_next = True
                elif origin == 'exit':
                    tok._basic_exit = True
                elif origin == 'select':
                    tok._basic_select = True
                tokens.append(tok)
                continue
            if self.pos + 3 <= n and source[self.pos:self.pos+3] == '//=':
                self.pos += 3; self.col += 3; tokens.append(Token(TokenType.FLOOR_DIV_EQ, '//=', line, col)); continue
            if self.pos + 2 <= n:
                two = source[self.pos:self.pos+2]
                if two == '**': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.POWER, '**', line, col)); continue
                elif two == '//': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.FLOOR_DIV, '//', line, col)); continue
                elif two == '..': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.RANGE, '..', line, col)); continue
                elif two == '==': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.EQEQ, '==', line, col)); continue
                elif two == '!=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.NE, '!=', line, col)); continue
                elif two == '<=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.LTE, '<=', line, col)); continue
                elif two == '>=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.GTE, '>=', line, col)); continue
                elif two == '+=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.PLUS_EQ, '+=', line, col)); continue
                elif two == '-=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.MINUS_EQ, '-=', line, col)); continue
                elif two == '*=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.STAR_EQ, '*=', line, col)); continue
                elif two == '/=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.SLASH_EQ, '/=', line, col)); continue
                elif two == '%=': self.pos += 2; self.col += 2; tokens.append(Token(TokenType.MOD_EQ, '%=', line, col)); continue
            tt = _SINGLE_CHAR_TOKENS.get(ch)
            if tt is not None:
                self.pos += 1; self.col += 1
                if tt in _OPEN_BRACKETS: self.bracket_depth += 1
                elif tt in _CLOSE_BRACKETS: self.bracket_depth = max(0, self.bracket_depth - 1)
                tokens.append(Token(tt, ch, line, col)); continue
            raise LexerError(f"Unexpected character: {ch!r}", line, col)
        tokens = self._coalesce_basic(tokens)
        tokens.append(Token(TokenType.EOF, None, self.line, self.col))
        return tokens

# ==================== PARSER ====================
class ParseError(Exception):
    __slots__ = ('message', 'line', 'col')
    def __init__(self, message, token=None):
        self.message = message
        if token: self.line = token.line; self.col = token.col
        else: self.line = 0; self.col = 0
    def __str__(self): return f"PyBASICSyntaxError: {self.message}\n  Line {self.line}, Col {self.col}"

class Parser:
    __slots__ = ('tokens', 'pos', 'filename', 'source')
    def __init__(self, tokens, filename="<stdin>", source=""):
        self.tokens = tokens; self.pos = 0; self.filename = filename; self.source = source
    def current(self): return self.tokens[self.pos]
    def peek(self, offset=1):
        idx = self.pos + offset
        return self.tokens[idx] if idx < len(self.tokens) else self.tokens[-1]
    def advance(self): tok = self.tokens[self.pos]; self.pos += 1; return tok
    def expect(self, token_type):
        tok = self.tokens[self.pos]
        if tok.tok_type != token_type: raise ParseError(f"Expected {token_type.name}, got {tok.tok_type.name} ({tok.value!r})", tok)
        self.pos += 1; return tok
    def match(self, *token_types): return self.tokens[self.pos].tok_type in token_types
    def skip_newlines(self):
        tokens = self.tokens; pos = self.pos; n = len(tokens)
        while pos < n and tokens[pos].tok_type == TokenType.NEWLINE: pos += 1
        self.pos = pos
    def parse(self):
        statements = []; self.skip_newlines(); tokens = self.tokens
        while tokens[self.pos].tok_type != TokenType.EOF:
            stmt = self.parse_statement()
            if stmt: statements.append(stmt)
            self.skip_newlines()
        return statements
    def parse_statement(self):
        tok = self.tokens[self.pos]; tt = tok.tok_type
        # PyBASIC: BASIC-style `PRINT expr[, expr...]` statement form.
        # Rewrites into an ExprStatement wrapping a PRINT(...) call.
        if (tt == TokenType.IDENTIFIER and tok.value == 'PRINT'
                and self.peek().tok_type not in (TokenType.EQ,
                                                 TokenType.PLUS_EQ,
                                                 TokenType.MINUS_EQ,
                                                 TokenType.STAR_EQ,
                                                 TokenType.SLASH_EQ,
                                                 TokenType.FLOOR_DIV_EQ,
                                                 TokenType.MOD_EQ,
                                                 TokenType.DOT,
                                                 TokenType.LPAREN)):
            return self.parse_print_statement()
        if tt == TokenType.IF: return self.parse_if()
        elif tt == TokenType.WHILE: return self.parse_while()
        elif tt == TokenType.FOR: return self.parse_for()
        elif tt == TokenType.SUB: return self.parse_function_def()
        elif tt == TokenType.ASYNC:
            if self.peek().tok_type == TokenType.SUB:
                self.pos += 1
                func_def = self.parse_function_def()
                func_def.is_async = True
                return func_def
            # fall through if not ASYNC SUB
        elif tt == TokenType.CLASS: return self.parse_class_def()
        elif tt == TokenType.SWITCH: return self.parse_switch()
        elif tt == TokenType.TRY: return self.parse_try()
        elif tt == TokenType.RAISE: return self.parse_raise()
        elif tt == TokenType.IMPORT: return self.parse_import()
        elif tt == TokenType.FROM: return self.parse_from_import()
        elif tt == TokenType.ASSERT: return self.parse_assert()
        elif tt == TokenType.PASS: self.pos += 1; return PassStatement(line=tok.line, col=tok.col)
        elif tt == TokenType.BREAK: self.pos += 1; return BreakStatement(line=tok.line, col=tok.col)
        elif tt == TokenType.CONTINUE: self.pos += 1; return ContinueStatement(line=tok.line, col=tok.col)
        elif tt == TokenType.RETURN: return self.parse_return()
        elif tt == TokenType.NEWLINE: self.pos += 1; return None
        elif tt == TokenType.MATMUL:
            # '@' at statement start is not valid in PyBASIC (no decorators).
            raise ParseError("Unexpected '@' at start of statement (decorators are not supported in PyBASIC)", tok)
        return self.parse_expr_or_assignment()
    def parse_assert(self):
        tok = self.tokens[self.pos]; self.pos += 1
        expr = self.parse_expression()
        msg = None
        if self.tokens[self.pos].tok_type == TokenType.COMMA:
            self.pos += 1
            msg = self.parse_expression()
        return AssertStatement(expr=expr, msg=msg, line=tok.line, col=tok.col)
    def parse_print_statement(self):
        """Parse `PRINT [expr[, expr...]]` into a PRINT(...) call."""
        tok = self.tokens[self.pos]; self.pos += 1  # consume PRINT
        args = []
        # Bare PRINT: no argument before end-of-statement
        if self.tokens[self.pos].tok_type in (TokenType.NEWLINE,
                                               TokenType.EOF,
                                               TokenType.END):
            pass
        else:
            args.append(self.parse_expression())
            while self.tokens[self.pos].tok_type == TokenType.COMMA:
                self.pos += 1
                args.append(self.parse_expression())
        func = Identifier(name='PRINT', line=tok.line, col=tok.col)
        call = FunctionCall(func=func, positional_args=args,
                            line=tok.line, col=tok.col)
        return ExprStatement(expr=call, line=tok.line, col=tok.col)
    def parse_expr_or_assignment(self):
        tok = self.tokens[self.pos]; expr = self.parse_expression(); tt = self.tokens[self.pos].tok_type
        if tt == TokenType.COMMA:
            targets = [expr]
            while self.tokens[self.pos].tok_type == TokenType.COMMA:
                self.pos += 1; targets.append(self.parse_expression())
            if self.tokens[self.pos].tok_type == TokenType.EQ:
                self.pos += 1; values = self.parse_value_list()
                return Assignment(targets=targets, values=values, line=tok.line, col=tok.col)
            else: raise ParseError("Expected '=' after multiple assignment targets", self.tokens[self.pos])
        if tt == TokenType.EQ:
            self.pos += 1; targets = [expr]; values = self.parse_value_list()
            return Assignment(targets=targets, values=values, line=tok.line, col=tok.col)
        if tt in (TokenType.PLUS_EQ, TokenType.MINUS_EQ, TokenType.STAR_EQ, TokenType.SLASH_EQ, TokenType.FLOOR_DIV_EQ, TokenType.MOD_EQ):
            op_tok = self.tokens[self.pos]; self.pos += 1; value = self.parse_expression()
            op_map = {TokenType.PLUS_EQ: '+', TokenType.MINUS_EQ: '-', TokenType.STAR_EQ: '*', TokenType.SLASH_EQ: '/', TokenType.FLOOR_DIV_EQ: '//', TokenType.MOD_EQ: '%'}
            return CompoundAssignment(target=expr, op=op_map[op_tok.tok_type], value=value, line=tok.line, col=tok.col)
        return ExprStatement(expr=expr, line=tok.line, col=tok.col)
    def parse_value_list(self):
        values = [self.parse_expression()]
        while self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1; values.append(self.parse_expression())
        return values
    def parse_return(self):
        tok = self.tokens[self.pos]; self.pos += 1; tt = self.tokens[self.pos].tok_type
        if tt in (TokenType.NEWLINE, TokenType.EOF, TokenType.END): return ReturnStatement(value=None, line=tok.line, col=tok.col)
        first_expr = self.parse_expression()
        if self.tokens[self.pos].tok_type == TokenType.COMMA:
            elements = [first_expr]
            while self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1; elements.append(self.parse_expression())
            return ReturnStatement(value=TupleLiteral(elements=elements, line=tok.line, col=tok.col), line=tok.line, col=tok.col)
        return ReturnStatement(value=first_expr, line=tok.line, col=tok.col)
    def parse_if(self):
        tok = self.tokens[self.pos]; self.pos += 1; condition = self.parse_expression(); self.expect(TokenType.THEN)
        then_body = self.parse_block_until(TokenType.ELSEIF, TokenType.ELSE, TokenType.END)
        elseif_clauses = []; else_body = None
        while self.tokens[self.pos].tok_type == TokenType.ELSEIF:
            self.pos += 1; cond = self.parse_expression(); self.expect(TokenType.THEN)
            body = self.parse_block_until(TokenType.ELSEIF, TokenType.ELSE, TokenType.END)
            elseif_clauses.append((cond, body))
        if self.tokens[self.pos].tok_type == TokenType.ELSE: self.pos += 1; else_body = self.parse_block_until(TokenType.END)
        self.expect(TokenType.END)
        return IfStatement(condition=condition, then_body=then_body, elseif_clauses=elseif_clauses, else_body=else_body, line=tok.line, col=tok.col)
    def parse_while(self):
        tok = self.tokens[self.pos]; self.pos += 1; condition = self.parse_expression(); self.expect(TokenType.DO)
        body = self.parse_block_until(TokenType.END); self.expect(TokenType.END)
        return WhileStatement(condition=condition, body=body, line=tok.line, col=tok.col)
    def parse_for(self):
        tok = self.tokens[self.pos]; self.pos += 1
        if self.tokens[self.pos].tok_type == TokenType.IDENTIFIER:
            var_tok = self.tokens[self.pos]; self.pos += 1; tt = self.tokens[self.pos].tok_type
            if tt == TokenType.EQ:
                self.pos += 1; start = self.parse_expression(); self.expect(TokenType.COMMA); end = self.parse_expression()
                step = None
                if self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1; step = self.parse_expression()
                self.expect(TokenType.DO); body = self.parse_block_until(TokenType.END); self.expect(TokenType.END)
                return ForNumericStatement(var_name=var_tok.value, start=start, end=end, step=step, body=body, line=tok.line, col=tok.col)
            elif tt == TokenType.IN:
                self.pos += 1; iterable = self.parse_expression(); self.expect(TokenType.DO)
                body = self.parse_block_until(TokenType.END); self.expect(TokenType.END)
                return ForCollectionStatement(var_names=[var_tok.value], iterable=iterable, body=body, line=tok.line, col=tok.col)
            elif tt == TokenType.COMMA:
                self.pos += 1; second_var = self.expect(TokenType.IDENTIFIER); self.expect(TokenType.IN)
                iterable = self.parse_expression(); self.expect(TokenType.DO)
                body = self.parse_block_until(TokenType.END); self.expect(TokenType.END)
                return ForCollectionStatement(var_names=[var_tok.value, second_var.value], iterable=iterable, body=body, line=tok.line, col=tok.col)
            else: raise ParseError(f"Expected '=', 'in', or ',' after variable name", self.tokens[self.pos])
        else: raise ParseError("Expected identifier after 'for'", self.tokens[self.pos])
    def parse_block_until(self, *end_keywords):
        body = []; self.skip_newlines(); tokens = self.tokens; end_set = end_keywords
        while tokens[self.pos].tok_type not in end_set and tokens[self.pos].tok_type != TokenType.EOF:
            stmt = self.parse_statement()
            if stmt: body.append(stmt)
            self.skip_newlines()
        return body
    def parse_function_def(self):
        tok = self.tokens[self.pos]; self.pos += 1; name_tok = self.expect(TokenType.IDENTIFIER); name = name_tok.value
        self.expect(TokenType.LPAREN); params, defaults, star_param, double_star_param = self.parse_params(); self.expect(TokenType.RPAREN)
        body = self.parse_block_until(TokenType.END); self.expect(TokenType.END)
        return FunctionDef(name=name, params=params, param_defaults=defaults, star_param=star_param,
                           double_star_param=double_star_param, body=body, line=tok.line, col=tok.col)
    def parse_params(self):
        params = []; defaults = {}; star_param = None; double_star_param = None
        if self.tokens[self.pos].tok_type == TokenType.RPAREN: return params, defaults, star_param, double_star_param
        while True:
            tt = self.tokens[self.pos].tok_type
            if tt == TokenType.POWER: self.pos += 1; double_star_param = self.expect(TokenType.IDENTIFIER).value
            elif tt == TokenType.STAR: self.pos += 1; star_param = self.expect(TokenType.IDENTIFIER).value
            elif tt == TokenType.IDENTIFIER:
                param_name = self.tokens[self.pos].value; self.pos += 1; params.append(param_name)
                if self.tokens[self.pos].tok_type == TokenType.EQ: self.pos += 1; defaults[param_name] = self.parse_expression()
            else: break
            if self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1
            else: break
        return params, defaults, star_param, double_star_param
    def parse_class_def(self):
        tok = self.tokens[self.pos]; self.pos += 1; name_tok = self.expect(TokenType.IDENTIFIER); name = name_tok.value
        parents = []
        if self.tokens[self.pos].tok_type == TokenType.EXTENDS:
            self.pos += 1
            parents.append(self.parse_postfix())
            while self.tokens[self.pos].tok_type == TokenType.COMMA:
                self.pos += 1; parents.append(self.parse_postfix())
        elif self.tokens[self.pos].tok_type == TokenType.LPAREN:
            self.pos += 1
            parents.append(self.parse_postfix())
            while self.tokens[self.pos].tok_type == TokenType.COMMA:
                self.pos += 1; parents.append(self.parse_postfix())
            self.expect(TokenType.RPAREN)
        methods = []; class_assignments = []; self.skip_newlines()
        tokens = self.tokens
        while tokens[self.pos].tok_type not in (TokenType.END, TokenType.EOF):
            tt = tokens[self.pos].tok_type
            if tt == TokenType.SUB:
                methods.append(self.parse_function_def())
            elif tt == TokenType.ASYNC:
                if self.peek().tok_type == TokenType.SUB:
                    self.pos += 1
                    func_def = self.parse_function_def()
                    func_def.is_async = True
                    methods.append(func_def)
                else:
                    stmt = self.parse_statement()
                    if stmt is not None: class_assignments.append(("__body__", stmt))
            elif tt == TokenType.NEWLINE:
                self.pos += 1
            elif tt == TokenType.IDENTIFIER and self.peek().tok_type == TokenType.EQ:
                assign_tok = tokens[self.pos]; self.pos += 1
                self.expect(TokenType.EQ)
                value_expr = self.parse_expression()
                class_assignments.append((assign_tok.value, value_expr))
            else:
                stmt = self.parse_statement()
                if stmt is not None:
                    class_assignments.append(("__body__", stmt))
            self.skip_newlines()
        self.expect(TokenType.END)
        return ClassDef(name=name, parents=parents, methods=methods,
                        class_assignments=class_assignments, line=tok.line, col=tok.col)
    def parse_switch(self):
        tok = self.tokens[self.pos]; self.pos += 1; expr = self.parse_expression(); self.skip_newlines()
        cases = []; default_body = None
        while self.tokens[self.pos].tok_type == TokenType.CASE:
            self.pos += 1; case_values = self.parse_case_values()
            body = self.parse_block_until(TokenType.CASE, TokenType.DEFAULT, TokenType.END)
            cases.append((case_values, body)); self.skip_newlines()
        if self.tokens[self.pos].tok_type == TokenType.DEFAULT: self.pos += 1; default_body = self.parse_block_until(TokenType.END)
        self.expect(TokenType.END)
        return SwitchStatement(expr=expr, cases=cases, default_body=default_body, line=tok.line, col=tok.col)
    def parse_case_values(self):
        first = self.parse_expression()
        if self.tokens[self.pos].tok_type == TokenType.RANGE: self.pos += 1; end = self.parse_expression(); return CaseRange(start=first, end=end, line=first.line, col=first.col)
        values = [first]
        while self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1; values.append(self.parse_expression())
        if len(values) > 1: return CaseValueList(values=values, line=first.line, col=first.col)
        return first
    def parse_try(self):
        tok = self.tokens[self.pos]; self.pos += 1
        try_body = self.parse_block_until(TokenType.CATCH, TokenType.FINALLY, TokenType.END)
        catch_clauses = []; finally_body = None
        while self.tokens[self.pos].tok_type == TokenType.CATCH:
            self.pos += 1; exc_type = self.expect(TokenType.IDENTIFIER).value; var_name = None
            if self.tokens[self.pos].tok_type == TokenType.AS: self.pos += 1; var_name = self.expect(TokenType.IDENTIFIER).value
            body = self.parse_block_until(TokenType.CATCH, TokenType.FINALLY, TokenType.END)
            catch_clauses.append((exc_type, var_name, body))
        if self.tokens[self.pos].tok_type == TokenType.FINALLY: self.pos += 1; finally_body = self.parse_block_until(TokenType.END)
        self.expect(TokenType.END)
        return TryStatement(try_body=try_body, catch_clauses=catch_clauses, finally_body=finally_body, line=tok.line, col=tok.col)
    def parse_raise(self):
        tok = self.tokens[self.pos]; self.pos += 1; exception_expr = self.parse_expression()
        return RaiseStatement(exception_expr=exception_expr, line=tok.line, col=tok.col)
    def parse_import(self):
        tok = self.tokens[self.pos]; self.pos += 1; parts = [self.expect(TokenType.IDENTIFIER).value]
        while self.tokens[self.pos].tok_type == TokenType.DOT: self.pos += 1; parts.append(self.expect(TokenType.IDENTIFIER).value)
        module_path = ".".join(parts); alias = None
        if self.tokens[self.pos].tok_type == TokenType.AS: self.pos += 1; alias = self.expect(TokenType.IDENTIFIER).value
        return ImportStatement(module_path=module_path, alias=alias, line=tok.line, col=tok.col)
    def parse_from_import(self):
        tok = self.tokens[self.pos]; self.pos += 1; parts = [self.expect(TokenType.IDENTIFIER).value]
        while self.tokens[self.pos].tok_type == TokenType.DOT: self.pos += 1; parts.append(self.expect(TokenType.IDENTIFIER).value)
        module_path = ".".join(parts); self.expect(TokenType.IMPORT); names = []
        while True:
            name = self.expect(TokenType.IDENTIFIER).value; alias = None
            if self.tokens[self.pos].tok_type == TokenType.AS: self.pos += 1; alias = self.expect(TokenType.IDENTIFIER).value
            names.append((name, alias))
            if self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1
            else: break
        return FromImportStatement(module_path=module_path, names=names, line=tok.line, col=tok.col)
    def parse_expression(self): return self.parse_or()
    def parse_or(self):
        left = self.parse_and()
        while self.tokens[self.pos].tok_type == TokenType.OR:
            op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_and()
            left = LogicalOr(left=left, right=right, line=op_tok.line, col=op_tok.col)
        return left
    def parse_and(self):
        left = self.parse_not()
        while self.tokens[self.pos].tok_type == TokenType.AND:
            op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_not()
            left = LogicalAnd(left=left, right=right, line=op_tok.line, col=op_tok.col)
        return left
    def parse_not(self):
        if self.tokens[self.pos].tok_type == TokenType.NOT:
            op_tok = self.tokens[self.pos]; self.pos += 1; operand = self.parse_not()
            return UnaryOp(op='not', operand=operand, line=op_tok.line, col=op_tok.col)
        return self.parse_comparison()
    def parse_comparison(self):
        left = self.parse_in_is()
        while True:
            tt = self.tokens[self.pos].tok_type
            if tt in (TokenType.EQEQ, TokenType.NE, TokenType.LT, TokenType.LTE, TokenType.GT, TokenType.GTE):
                op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_in_is()
                left = ComparisonOp(op=op_tok.value, left=left, right=right, line=op_tok.line, col=op_tok.col)
            else: break
        return left
    def parse_bitwise(self):
        left = self.parse_additive()
        while self.tokens[self.pos].tok_type == TokenType.BITWISE_OR:
            op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_additive()
            left = BinaryOp(op='|', left=left, right=right, line=op_tok.line, col=op_tok.col)
        return left
    def parse_in_is(self):
        left = self.parse_bitwise(); tt = self.tokens[self.pos].tok_type
        if tt == TokenType.IN:
            op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_additive()
            return BinaryOp(op='in', left=left, right=right, line=op_tok.line, col=op_tok.col)
        if tt == TokenType.NOT:
            save_pos = self.pos; self.pos += 1
            if self.tokens[self.pos].tok_type == TokenType.IN:
                self.pos += 1; right = self.parse_additive(); return NotIn(left=left, right=right, line=save_pos, col=0)
            else: self.pos = save_pos
        if tt == TokenType.IS:
            op_tok = self.tokens[self.pos]; self.pos += 1
            if self.tokens[self.pos].tok_type == TokenType.NOT:
                self.pos += 1; right = self.parse_additive(); return IsNot(left=left, right=right, line=op_tok.line, col=op_tok.col)
            else: right = self.parse_additive(); return ComparisonOp(op='is', left=left, right=right, line=op_tok.line, col=op_tok.col)
        return left
    def parse_additive(self):
        left = self.parse_multiplicative()
        while True:
            tt = self.tokens[self.pos].tok_type
            if tt == TokenType.PLUS or tt == TokenType.MINUS:
                op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_multiplicative()
                left = BinaryOp(op=op_tok.value, left=left, right=right, line=op_tok.line, col=op_tok.col)
            else: break
        return left
    def parse_multiplicative(self):
        left = self.parse_unary()
        while True:
            tt = self.tokens[self.pos].tok_type
            if tt in (TokenType.STAR, TokenType.SLASH, TokenType.FLOOR_DIV, TokenType.MOD, TokenType.MATMUL):
                op_tok = self.tokens[self.pos]; self.pos += 1; right = self.parse_unary()
                left = BinaryOp(op=op_tok.value, left=left, right=right, line=op_tok.line, col=op_tok.col)
            else: break
        return left
    def parse_power(self):
        base = self.parse_postfix()
        if self.tokens[self.pos].tok_type == TokenType.POWER:
            op_tok = self.tokens[self.pos]; self.pos += 1; exp = self.parse_unary()
            return BinaryOp(op='**', left=base, right=exp, line=op_tok.line, col=op_tok.col)
        return base
    def parse_unary(self):
        tt = self.tokens[self.pos].tok_type
        if tt == TokenType.AWAIT:
            tok = self.tokens[self.pos]; self.pos += 1; operand = self.parse_unary()
            return AwaitExpr(expr=operand, line=tok.line, col=tok.col)
        if tt == TokenType.MINUS:
            op_tok = self.tokens[self.pos]; self.pos += 1; operand = self.parse_unary()
            return UnaryOp(op='-', operand=operand, line=op_tok.line, col=op_tok.col)
        if tt == TokenType.PLUS: self.pos += 1; return self.parse_unary()
        return self.parse_power()
    def parse_postfix(self):
        expr = self.parse_primary()
        while True:
            tt = self.tokens[self.pos].tok_type
            if tt == TokenType.DOT:
                dot_tok = self.tokens[self.pos]; self.pos += 1; member_tok = self.expect(TokenType.IDENTIFIER)
                expr = MemberAccess(obj=expr, member=member_tok.value, line=dot_tok.line, col=dot_tok.col)
            elif tt == TokenType.LBRACKET:
                bracket_tok = self.tokens[self.pos]; self.pos += 1; start = None; stop = None; step = None
                if self.tokens[self.pos].tok_type == TokenType.COLON:
                    self.pos += 1
                    if self.tokens[self.pos].tok_type not in (TokenType.COLON, TokenType.RBRACKET): stop = self.parse_expression()
                    if self.tokens[self.pos].tok_type == TokenType.COLON:
                        self.pos += 1
                        if self.tokens[self.pos].tok_type != TokenType.RBRACKET: step = self.parse_expression()
                    self.expect(TokenType.RBRACKET)
                    expr = SliceAccess(obj=expr, start=start, stop=stop, step=step, line=bracket_tok.line, col=bracket_tok.col)
                else:
                    first_expr = self.parse_expression()
                    if self.tokens[self.pos].tok_type == TokenType.COLON:
                        self.pos += 1; start = first_expr
                        if self.tokens[self.pos].tok_type not in (TokenType.COLON, TokenType.RBRACKET): stop = self.parse_expression()
                        if self.tokens[self.pos].tok_type == TokenType.COLON:
                            self.pos += 1
                            if self.tokens[self.pos].tok_type != TokenType.RBRACKET: step = self.parse_expression()
                        self.expect(TokenType.RBRACKET)
                        expr = SliceAccess(obj=expr, start=start, stop=stop, step=step, line=bracket_tok.line, col=bracket_tok.col)
                    else:
                        if self.tokens[self.pos].tok_type == TokenType.COMMA:
                            elements = [first_expr]
                            while self.tokens[self.pos].tok_type == TokenType.COMMA:
                                self.pos += 1
                                elements.append(self.parse_expression())
                            self.expect(TokenType.RBRACKET)
                            index_expr = TupleLiteral(elements=elements, line=bracket_tok.line, col=bracket_tok.col)
                            expr = IndexAccess(obj=expr, index=index_expr, line=bracket_tok.line, col=bracket_tok.col)
                        else:
                            self.expect(TokenType.RBRACKET)
                            expr = IndexAccess(obj=expr, index=first_expr, line=bracket_tok.line, col=bracket_tok.col)
            elif tt == TokenType.LPAREN:
                paren_tok = self.tokens[self.pos]; self.pos += 1
                positional_args, keyword_args, star_args, double_star_kwargs = self.parse_call_args()
                self.expect(TokenType.RPAREN)
                expr = FunctionCall(func=expr, positional_args=positional_args, keyword_args=keyword_args, star_args=star_args, double_star_kwargs=double_star_kwargs, line=paren_tok.line, col=paren_tok.col)
            else: break
        return expr
    def parse_call_args(self):
        positional_args = []; keyword_args = []; star_args = []; double_star_kwargs = []
        if self.tokens[self.pos].tok_type == TokenType.RPAREN: return positional_args, keyword_args, star_args, double_star_kwargs
        seen_keyword = False
        while True:
            tt = self.tokens[self.pos].tok_type
            if tt == TokenType.POWER: self.pos += 1; double_star_kwargs.append(self.parse_expression()); seen_keyword = True
            elif tt == TokenType.STAR: self.pos += 1; star_args.append(self.parse_expression())
            elif tt == TokenType.IDENTIFIER and self.tokens[self.pos+1].tok_type == TokenType.EQ:
                name = self.tokens[self.pos].value; self.pos += 2; value = self.parse_expression()
                keyword_args.append((name, value)); seen_keyword = True
            else:
                if seen_keyword: raise ParseError("Positional argument follows keyword argument", self.tokens[self.pos])
                positional_args.append(self.parse_expression())
            if self.tokens[self.pos].tok_type == TokenType.COMMA:
                self.pos += 1
                if self.tokens[self.pos].tok_type == TokenType.RPAREN: break
            else: break
        return positional_args, keyword_args, star_args, double_star_kwargs
    def parse_primary(self):
        tok = self.tokens[self.pos]; tt = tok.tok_type
        if tt == TokenType.NULL: self.pos += 1; return NullLiteral(line=tok.line, col=tok.col)
        elif tt == TokenType.TRUE: self.pos += 1; return BoolLiteral(value=True, line=tok.line, col=tok.col)
        elif tt == TokenType.FALSE: self.pos += 1; return BoolLiteral(value=False, line=tok.line, col=tok.col)
        elif tt == TokenType.INTEGER: self.pos += 1; return IntLiteral(value=tok.value, line=tok.line, col=tok.col)
        elif tt == TokenType.FLOAT: self.pos += 1; return FloatLiteral(value=tok.value, line=tok.line, col=tok.col)
        elif tt == TokenType.STRING:
            self.pos += 1; parts = []
            for p in tok.value:
                if p[0] == 'literal': parts.append(StringPart(type='literal', value=p[1]))
                elif p[0] == 'interp':
                    sub_lexer = Lexer(p[1]); sub_tokens = sub_lexer.tokenize(); sub_parser = Parser(sub_tokens)
                    interp_nodes = sub_parser.parse()
                    if interp_nodes: parts.append(StringPart(type='interp', value=interp_nodes[0]))
                    else: parts.append(StringPart(type='interp', value=NullLiteral()))
            return StringLiteral(parts=parts, line=tok.line, col=tok.col)
        elif tt == TokenType.MULTILINE_STRING:
            self.pos += 1; parts = []
            for p in tok.value:
                if p[0] == 'literal': parts.append(StringPart(type='literal', value=p[1]))
                elif p[0] == 'interp':
                    sub_lexer = Lexer(p[1]); sub_tokens = sub_lexer.tokenize(); sub_parser = Parser(sub_tokens)
                    interp_nodes = sub_parser.parse()
                    if interp_nodes: parts.append(StringPart(type='interp', value=interp_nodes[0]))
                    else: parts.append(StringPart(type='interp', value=NullLiteral()))
            return MultilineStringLiteral(parts=parts, line=tok.line, col=tok.col)
        elif tt == TokenType.IDENTIFIER: self.pos += 1; return Identifier(name=tok.value, line=tok.line, col=tok.col)
        elif tt == TokenType.SUPER: self.pos += 1; return SuperExpr(line=tok.line, col=tok.col)
        elif tt == TokenType.LAMBDA: return self.parse_lambda()
        elif tt == TokenType.LPAREN:
            self.pos += 1; expr = self.parse_expression()
            if self.tokens[self.pos].tok_type == TokenType.COMMA:
                elements = [expr]
                while self.tokens[self.pos].tok_type == TokenType.COMMA:
                    self.pos += 1
                    if self.tokens[self.pos].tok_type == TokenType.RPAREN:
                        break
                    elements.append(self.parse_expression())
                self.expect(TokenType.RPAREN)
                return TupleLiteral(elements=elements, line=tok.line, col=tok.col)
            self.expect(TokenType.RPAREN); return expr
        elif tt == TokenType.LBRACKET: return self.parse_list_literal_or_comprehension()
        elif tt == TokenType.LBRACE: return self.parse_dict_literal_or_comprehension()
        else: raise ParseError(f"Unexpected token in expression: {tt.name} ({tok.value!r})", tok)
    def parse_lambda(self):
        tok = self.tokens[self.pos]; self.pos += 1; params = []; param_defaults = {}
        if self.tokens[self.pos].tok_type == TokenType.IDENTIFIER:
            params.append(self.tokens[self.pos].value); self.pos += 1
            while self.tokens[self.pos].tok_type == TokenType.COMMA: self.pos += 1; params.append(self.expect(TokenType.IDENTIFIER).value)
        self.expect(TokenType.COLON); body = self.parse_expression()
        return LambdaExpr(params=params, param_defaults=param_defaults, body=body, line=tok.line, col=tok.col)
    def parse_list_literal_or_comprehension(self):
        tok = self.tokens[self.pos]; self.pos += 1
        if self.tokens[self.pos].tok_type == TokenType.RBRACKET: self.pos += 1; return ListLiteral(elements=[], line=tok.line, col=tok.col)
        first_elem = self.parse_expression()
        if self.tokens[self.pos].tok_type == TokenType.FOR:
            loops = self.parse_comprehension_loops(); self.expect(TokenType.RBRACKET)
            return ListComprehension(element_expr=first_elem, loops=loops, line=tok.line, col=tok.col)
        elements = [first_elem]
        while self.tokens[self.pos].tok_type == TokenType.COMMA:
            self.pos += 1
            if self.tokens[self.pos].tok_type == TokenType.RBRACKET: break
            elements.append(self.parse_expression())
        self.expect(TokenType.RBRACKET); return ListLiteral(elements=elements, line=tok.line, col=tok.col)
    def parse_dict_literal_or_comprehension(self):
        tok = self.tokens[self.pos]; self.pos += 1
        if self.tokens[self.pos].tok_type == TokenType.RBRACE: self.pos += 1; return DictLiteral(entries=[], line=tok.line, col=tok.col)
        key = self.parse_expression()
        if self.tokens[self.pos].tok_type != TokenType.COLON: raise ParseError(f"Expected ':' in dictionary, got {self.tokens[self.pos].tok_type.name}", self.tokens[self.pos])
        self.pos += 1; value = self.parse_expression()
        if self.tokens[self.pos].tok_type == TokenType.FOR:
            loops = self.parse_comprehension_loops(); self.expect(TokenType.RBRACE)
            return DictComprehension(key_expr=key, value_expr=value, loops=loops, line=tok.line, col=tok.col)
        entries = [(key, value)]
        while self.tokens[self.pos].tok_type == TokenType.COMMA:
            self.pos += 1
            if self.tokens[self.pos].tok_type == TokenType.RBRACE: break
            k = self.parse_expression()
            if self.tokens[self.pos].tok_type != TokenType.COLON: raise ParseError(f"Expected ':' in dictionary, got {self.tokens[self.pos].tok_type.name}", self.tokens[self.pos])
            self.pos += 1; v = self.parse_expression(); entries.append((k, v))
        self.expect(TokenType.RBRACE); return DictLiteral(entries=entries, line=tok.line, col=tok.col)
    def parse_comprehension_loops(self):
        loops = []
        while self.tokens[self.pos].tok_type == TokenType.FOR:
            self.pos += 1; var_name = self.expect(TokenType.IDENTIFIER).value; self.expect(TokenType.IN)
            iterable = self.parse_expression()
            filter_expr = None
            if self.tokens[self.pos].tok_type == TokenType.IF: self.pos += 1; filter_expr = self.parse_expression()
            loops.append((var_name, iterable, filter_expr))
        return loops

# ==================== EVALUATOR ====================
def is_truthy(value):
    if value is None or value is False: return False
    if value is True: return True
    t = type(value)
    if t is int or t is float: return value != 0
    if t is str or t is list or t is tuple or t is dict: return len(value) > 0
    if isinstance(value, (PyLuaClass, PyLuaFunction, BoundMethod, ClassMethod, SuperProxy)):
        return True
    try:
        return bool(value)
    except (TypeError, ValueError) as e:
        raise TypeError_(f"truth value of {t.__name__} is ambiguous: {e}")

# =================================================================
# CLI COLOR SYSTEM
# =================================================================
_RESET = "\033[0m"

_FG = {
    "black": "30", "red": "31", "green": "32", "yellow": "33",
    "blue": "34", "magenta": "35", "cyan": "36", "white": "37",
    "gray": "90", "grey": "90",
    "bright_black": "90", "bright_red": "91", "bright_green": "92",
    "bright_yellow": "93", "bright_blue": "94", "bright_magenta": "95",
    "bright_cyan": "96", "bright_white": "97",
}
_BG = {k: str(int(v) + 10) for k, v in _FG.items()}

def _resolve_color(name, is_bg=False):
    if name is None:
        return ""
    if isinstance(name, (list, tuple)) and len(name) == 3:
        try:
            r, g, b = int(name[0]), int(name[1]), int(name[2])
            code = "48" if is_bg else "38"
            return "\033[" + code + ";2;" + str(r) + ";" + str(g) + ";" + str(b) + "m"
        except (TypeError, ValueError):
            return ""
    s = str(name).strip().lower()
    if not s:
        return ""
    if s.startswith("#") and len(s) == 7:
        try:
            r, g, b = int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16)
            code = "48" if is_bg else "38"
            return "\033[" + code + ";2;" + str(r) + ";" + str(g) + ";" + str(b) + "m"
        except ValueError:
            return ""
    if s.startswith("bg:"):
        s = s[3:]
        is_bg = True
    dim = False
    bright = False
    if s.startswith("dim_"):
        dim = True
        s = s[4:]
    if s.startswith("bright_"):
        bright = True
        s = s[7:]
    code = (_BG if is_bg else _FG).get(s)
    if code is None:
        return ""
    prefix = ""
    if dim:
        prefix = "\033[2m"
    elif bright:
        prefix = "\033[1m"
    return prefix + "\033[" + code + "m"

def _cls():
    try:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    except Exception:
        pass
    return None

def _locate(row, col):
    try:
        sys.stdout.write("\033[" + str(max(1, int(row))) + ";"
                         + str(max(1, int(col))) + "H")
        sys.stdout.flush()
    except (TypeError, ValueError):
        pass
    return None

class Evaluator:
    def __init__(self):
        self.global_env = Environment(); self._dispatch = {}; self._module_cache = {}
        self._call_stack = []
        self._setup_dispatch(); self.setup_builtins()
        self._install_uppercase_builtin_aliases()
    def _setup_dispatch(self):
        d = self._dispatch
        d[NullLiteral] = self._eval_null; d[BoolLiteral] = self._eval_bool; d[IntLiteral] = self._eval_int; d[FloatLiteral] = self._eval_float
        d[StringLiteral] = self._eval_string; d[MultilineStringLiteral] = self._eval_string; d[Identifier] = self._eval_identifier
        d[UnaryOp] = self._eval_unary; d[BinaryOp] = self._eval_binary; d[ComparisonOp] = self._eval_comparison
        d[LogicalAnd] = self._eval_logical_and; d[LogicalOr] = self._eval_logical_or; d[NotIn] = self._eval_not_in; d[IsNot] = self._eval_is_not
        d[MemberAccess] = self._eval_member_access; d[IndexAccess] = self._eval_index_access
        d[SliceAccess] = self._eval_slice_access; d[FunctionCall] = self._eval_function_call; d[LambdaExpr] = self._eval_lambda
        d[ListLiteral] = self._eval_list; d[DictLiteral] = self._eval_dict; d[TupleLiteral] = self._eval_tuple
        d[ListComprehension] = self._eval_list_comp; d[DictComprehension] = self._eval_dict_comp; d[SuperExpr] = self._eval_super
        d[Assignment] = self._eval_assignment; d[CompoundAssignment] = self._eval_compound_assignment; d[ExprStatement] = self._eval_expr_statement
        d[IfStatement] = self._eval_if; d[WhileStatement] = self._eval_while; d[ForCollectionStatement] = self._eval_for_collection
        d[ForNumericStatement] = self._eval_for_numeric; d[BreakStatement] = self._eval_break; d[ContinueStatement] = self._eval_continue
        d[ReturnStatement] = self._eval_return; d[FunctionDef] = self._eval_function_def; d[ClassDef] = self._eval_class_def
        d[SwitchStatement] = self._eval_switch; d[TryStatement] = self._eval_try; d[RaiseStatement] = self._eval_raise
        d[ImportStatement] = self._eval_import; d[FromImportStatement] = self._eval_from_import
        d[AssertStatement] = self._eval_assert
        d[PassStatement] = self._eval_pass
        d[AwaitExpr] = self._eval_await
    def _install_uppercase_builtin_aliases(self):
        vars_ = self.global_env.variables
        for name in list(vars_.keys()):
            if name.startswith('__') and name.endswith('__'):
                continue
            upper = name.upper()
            if upper != name and upper not in vars_:
                vars_[upper] = vars_[name]

    def setup_builtins(self):
        env = self.global_env
        def builtin_print(*args, sep=" ", end="\n", color=None, bg=None, **kwargs):
            text = sep.join(str(a) for a in args)
            fg = _resolve_color(color, is_bg=False) if color is not None else ""
            bk = _resolve_color(bg, is_bg=True) if bg is not None else ""
            if fg or bk:
                sys.stdout.write(fg + bk + text + _RESET + end)
            else:
                sys.stdout.write(text + end)
            sys.stdout.flush()
        def builtin_input(prompt=""):
            return input(str(prompt))
        def builtin_len(x):
            return len(x)
        def builtin_type(x):
            return type(x).__name__
        def builtin_int(x=0, base=None):
            if base is None:
                return int(x)
            return int(x, base)
        def builtin_float(x=0.0):
            return float(x)
        def builtin_str(x=""):
            return str(x)
        def builtin_bool(x=False):
            return bool(x)
        def builtin_abs(x):
            return abs(x)
        def builtin_min(*args):
            return min(*args)
        def builtin_max(*args):
            return max(*args)
        def builtin_sum(iterable, start=0):
            return sum(iterable, start)
        def builtin_range(*args):
            return list(range(*args))
        def builtin_enumerate(iterable, start=0):
            return list(enumerate(iterable, start))
        def builtin_zip(*iterables):
            return list(zip(*iterables))
        def builtin_map(fn, *iterables):
            return list(map(fn, *iterables))
        def builtin_filter(fn, iterable):
            return list(filter(fn, iterable))
        def builtin_sorted(iterable, key=None, reverse=False):
            return sorted(iterable, key=key, reverse=reverse)
        def builtin_reversed(iterable):
            return list(reversed(iterable))
        def builtin_list(x=()):
            return list(x)
        def builtin_tuple(x=()):
            return tuple(x)
        def builtin_dict(x=None, **kw):
            if x is None: return dict(**kw)
            return dict(x, **kw)
        def builtin_set(x=()):
            return set(x)
        def builtin_ord(x):
            return ord(x)
        def builtin_chr(x):
            return chr(x)
        def builtin_hex(x):
            return hex(x)
        def builtin_bin(x):
            return bin(x)
        def builtin_round(x, ndigits=None):
            if ndigits is None: return round(x)
            return round(x, ndigits)
        def builtin_isinstance(x, cls):
            # Uppercase casts shadow the Python types (INT is builtin_int),
            # so map them back for the documented ISINSTANCE(x, INT) form.
            cast_map = {builtin_int: int, builtin_str: str,
                        builtin_float: float, builtin_bool: bool}
            if cls in cast_map:
                cls = cast_map[cls]
            if isinstance(cls, PyLuaClass):
                if isinstance(x, PyLuaInstance):
                    return cls in x.class_.compute_mro()
                return False
            if isinstance(cls, tuple):
                return any(builtin_isinstance(x, c) for c in cls)
            return isinstance(x, cls)
        def builtin_issubclass(a, b):
            if isinstance(a, PyLuaClass) or isinstance(b, PyLuaClass):
                a_mro = a.compute_mro() if isinstance(a, PyLuaClass) else [a]
                b_list = list(b) if isinstance(b, tuple) else [b]
                for c in a_mro:
                    if isinstance(c, PyLuaClass):
                        if c in b_list:
                            return True
                    elif isinstance(c, type) and any(
                            isinstance(t, type) and issubclass(c, t)
                            for t in b_list):
                        return True
                return False
            return issubclass(a, b)
        def builtin_hasattr(x, name):
            try:
                getattr(x, name); return True
            except AttributeError:
                return False
        def builtin_getattr(x, name, default=None):
            try:
                return getattr(x, name)
            except AttributeError:
                if default is not None: return default
                raise
        def builtin_callable(x):
            return callable(x)
        def builtin_iter(x):
            return iter(x)
        def builtin_next(it, default=None):
            try:
                return next(it)
            except StopIteration:
                if default is not None: return default
                raise
        def builtin_id(x):
            return id(x)
        def builtin_hash(x):
            return hash(x)
        def builtin_repr(x):
            return repr(x)
        def builtin_any(x):
            return any(x)
        def builtin_all(x):
            return all(x)
        def builtin_open(*args, **kwargs):
            return open(*args, **kwargs)
        def builtin_format(*args, **kwargs):
            return format(*args, **kwargs)
        def builtin_hex_(*args): return hex(*args)
        def builtin_task_run(task_id, target, *args):
            script_env = getattr(self, '_script_env', None) or self.global_env
            try:
                func = script_env.get(str(target))
            except NameError:
                func = None
            if not callable(func):
                raise TypeError_(f"TASK_RUN: no SUB or FUNCTION named '{target}'")
            return _start_task(self, task_id, func, list(args))
        env.variables.update({
            'print': builtin_print, 'input': builtin_input, 'len': builtin_len,
            'type': builtin_type, 'int': builtin_int, 'float': builtin_float,
            'str': builtin_str, 'bool': builtin_bool, 'abs': builtin_abs,
            'min': builtin_min, 'max': builtin_max, 'sum': builtin_sum,
            'range': builtin_range, 'enumerate': builtin_enumerate, 'zip': builtin_zip,
            'map': builtin_map, 'filter': builtin_filter, 'sorted': builtin_sorted,
            'reversed': builtin_reversed, 'list': builtin_list, 'tuple': builtin_tuple,
            'dict': builtin_dict, 'set': builtin_set, 'ord': builtin_ord, 'chr': builtin_chr,
            'hex': builtin_hex, 'bin': builtin_bin, 'round': builtin_round,
            'isinstance': builtin_isinstance, 'issubclass': builtin_issubclass,
            'task_run': builtin_task_run,
            'hasattr': builtin_hasattr, 'getattr': builtin_getattr,
            'callable': builtin_callable, 'iter': builtin_iter, 'next': builtin_next,
            'id': builtin_id, 'hash': builtin_hash, 'repr': builtin_repr,
            'any': builtin_any, 'all': builtin_all, 'open': builtin_open,
            'format': builtin_format, 'cls': _cls, 'locate': _locate,
            'True': True, 'False': False, 'None': None,
            'ValueError': ValueError_, 'TypeError': TypeError_, 'IndexError': IndexError_,
            'KeyError': KeyError_, 'NameError': NameError_, 'ZeroDivisionError': ZeroDivisionError_,
            'RuntimeError': RuntimeError_, 'ImportError': ImportError_, 'AttributeError': AttributeError_,
            'AssertionError': AssertionError_, 'NotImplementedError': NotImplementedError_,
            'OverflowError': OverflowError_, 'OSError': OSError_, 'FileNotFoundError': FileNotFoundError_,
            'StopIteration': StopIteration_, 'Exception': PyLuaException,
        })
        env.variables.update(EXTENDED_BUILTINS)
        env.variables['__name__'] = '__main__'

    # ---- Core eval ----
    def evaluate(self, node, env):
        handler = self._dispatch.get(type(node))
        if handler is None:
            raise RuntimeError_(f"no evaluator for node type {type(node).__name__}")
        return handler(node, env)
    def _eval_null(self, node, env): return None
    def _eval_bool(self, node, env): return node.value
    def _eval_int(self, node, env): return node.value
    def _eval_float(self, node, env): return node.value
    def _eval_string(self, node, env):
        out = []
        for p in node.parts:
            if p.type == 'literal': out.append(p.value)
            else: out.append(str(self.evaluate(p.value, env)))
        return "".join(out)
    def _eval_identifier(self, node, env):
        try:
            return env.get(node.name)
        except NameError:
            # PyBASIC: lowercase `super` inside a method resolves to SuperProxy
            if node.name.lower() == 'super' and env.has('self'):
                inst = env.get('self')
                if isinstance(inst, PyLuaInstance):
                    return SuperProxy(inst)
            raise NameError_(f"undefined variable: {node.name}", node.line, node.col)
    def _eval_unary(self, node, env):
        v = self.evaluate(node.operand, env)
        if node.op == 'not': return not is_truthy(v)
        if node.op == '-':
            if isinstance(v, PyLuaInstance):
                return -v
            return -v
        return v
    def _eval_binary(self, node, env):
        l = self.evaluate(node.left, env); r = self.evaluate(node.right, env)
        op = node.op
        try:
            if op == '+': return l + r
            if op == '-': return l - r
            if op == '*': return l * r
            if op == '/':
                if r == 0: raise ZeroDivisionError_("division by zero", node.line, node.col)
                return l / r
            if op == '//':
                if r == 0: raise ZeroDivisionError_("integer division by zero", node.line, node.col)
                return l // r
            if op == '%':
                if r == 0: raise ZeroDivisionError_("modulo by zero", node.line, node.col)
                return l % r
            if op == '**': return l ** r
            if op == '|': return l | r
            if op == 'in': return l in r
            if op == '@': return l @ r
        except PyLuaException:
            raise
        except ZeroDivisionError as e:
            raise ZeroDivisionError_(str(e), node.line, node.col)
        except TypeError as e:
            raise TypeError_(str(e), node.line, node.col)
        raise TypeError_(f"unsupported operand type(s) for {op}: {type(l).__name__} and {type(r).__name__}", node.line, node.col)
    def _eval_comparison(self, node, env):
        l = self.evaluate(node.left, env); r = self.evaluate(node.right, env)
        op = node.op
        if op == '==': return l == r
        if op == '!=': return l != r
        if op == '<': return l < r
        if op == '<=': return l <= r
        if op == '>': return l > r
        if op == '>=': return l >= r
        if op == 'is': return l is r
        raise TypeError_(f"unknown comparison operator: {op}")
    def _eval_logical_and(self, node, env):
        l = self.evaluate(node.left, env)
        if not is_truthy(l): return l
        return self.evaluate(node.right, env)
    def _eval_logical_or(self, node, env):
        l = self.evaluate(node.left, env)
        if is_truthy(l): return l
        return self.evaluate(node.right, env)
    def _eval_not_in(self, node, env):
        l = self.evaluate(node.left, env); r = self.evaluate(node.right, env)
        return l not in r
    def _eval_is_not(self, node, env):
        l = self.evaluate(node.left, env); r = self.evaluate(node.right, env)
        return l is not r
    def _eval_member_access(self, node, env):
        obj = self.evaluate(node.obj, env)
        name = node.member
        if isinstance(obj, PyLuaInstance):
            attrs = obj.attributes
            if name in attrs:
                val = attrs[name]
                if isinstance(val, PyLuaFunction):
                    return BoundMethod(val, obj)
                return val
            method = obj.class_.get_method(name)
            if method: return BoundMethod(method, obj)
            # Check class-level data attributes (class assignments like
            # `host = "localhost"` live in cls.methods alongside methods).
            for cls in obj.class_.compute_mro():
                if name in cls.methods:
                    val = cls.methods[name]
                    if not isinstance(val, PyLuaFunction):
                        return val
            if obj._py_object is not None:
                return getattr(obj._py_object, name)
            raise AttributeError_(f"'{obj.class_.name}' object has no attribute '{name}'", node.line, node.col)
        if isinstance(obj, PyLuaClass):
            method = obj.get_method(name)
            if method is not None:
                if isinstance(method, PyLuaFunction):
                    if method.name == 'new':
                        return ClassMethod(method, obj)
                    return method
                # Non-function class-level value (e.g. host = "localhost")
                return method
            if name in obj.methods: return obj.methods[name]
            raise AttributeError_(f"class '{obj.name}' has no attribute '{name}'", node.line, node.col)
        if isinstance(obj, SuperProxy):
            inst = obj.instance
            mro = inst.class_.compute_mro()
            start = obj.start_class
            start_idx = 0
            for i, c in enumerate(mro):
                if c is start:
                    start_idx = i; break
            for c in mro[start_idx:]:
                if not isinstance(c, PyLuaClass):
                    continue
                if name in c.methods:
                    return BoundMethod(c.methods[name], inst, owner_class=c)
            if inst._py_object is not None:
                return getattr(inst._py_object, name)
            raise AttributeError_(f"super has no attribute '{name}'", node.line, node.col)
        if isinstance(obj, PyLuaModule):
            if name in obj.attributes: return obj.attributes[name]
            raise AttributeError_(f"module '{obj.name}' has no attribute '{name}'", node.line, node.col)
        if isinstance(obj, ModuleProxy):
            return getattr(obj, name)
        try:
            return getattr(obj, name)
        except AttributeError:
            raise AttributeError_(f"'{type(obj).__name__}' object has no attribute '{name}'", node.line, node.col)
    def _eval_index_access(self, node, env):
        obj = self.evaluate(node.obj, env)
        idx = self.evaluate(node.index, env)
        try:
            return obj[idx]
        except IndexError as e:
            raise IndexError_(str(e), node.line, node.col)
        except KeyError as e:
            raise KeyError_(str(e), node.line, node.col)
        except TypeError as e:
            raise TypeError_(str(e), node.line, node.col)
    def _eval_slice_access(self, node, env):
        obj = self.evaluate(node.obj, env)
        start = self.evaluate(node.start, env) if node.start is not None else None
        stop = self.evaluate(node.stop, env) if node.stop is not None else None
        step = self.evaluate(node.step, env) if node.step is not None else None
        try:
            return obj[start:stop:step]
        except TypeError as e:
            raise TypeError_(str(e), node.line, node.col)
    def _eval_function_call(self, node, env):
        func = self.evaluate(node.func, env)
        pos = [self.evaluate(a, env) for a in node.positional_args]
        for star_expr in node.star_args:
            star_val = self.evaluate(star_expr, env)
            pos.extend(star_val)
        kw = {}
        for name, val_expr in node.keyword_args:
            kw[name] = self.evaluate(val_expr, env)
        for dstar_expr in node.double_star_kwargs:
            dstar_val = self.evaluate(dstar_expr, env)
            kw.update(dstar_val)
        try:
            return func(*pos, **kw)
        except PyLuaException:
            raise
        except TypeError as e:
            raise TypeError_(str(e), node.line, node.col)
        except ValueError as e:
            raise ValueError_(str(e), node.line, node.col)
        except IndexError as e:
            raise IndexError_(str(e), node.line, node.col)
        except KeyError as e:
            raise KeyError_(str(e), node.line, node.col)
        except ZeroDivisionError as e:
            raise ZeroDivisionError_(str(e), node.line, node.col)
        except AttributeError as e:
            raise AttributeError_(str(e), node.line, node.col)
        except RuntimeError as e:
            raise RuntimeError_(str(e), node.line, node.col)
        except AssertionError as e:
            raise AssertionError_(str(e), node.line, node.col)
        except NotImplementedError as e:
            raise NotImplementedError_(str(e), node.line, node.col)
        except OverflowError as e:
            raise OverflowError_(str(e), node.line, node.col)
    def _eval_lambda(self, node, env):
        func = PyLuaFunction(name='<lambda>', params=node.params, param_defaults=node.param_defaults,
                             star_param=None, double_star_param=None, body=[ReturnStatement(value=node.body)], env=env)
        func._evaluator = self
        return func
    def _eval_list(self, node, env):
        result = []
        for e in node.elements:
            result.append(self.evaluate(e, env))
        return result
    def _eval_dict(self, node, env):
        result = {}
        for k_node, v_node in node.entries:
            result[self.evaluate(k_node, env)] = self.evaluate(v_node, env)
        return result
    def _eval_tuple(self, node, env):
        return tuple(self.evaluate(e, env) for e in node.elements)
    def _eval_list_comp(self, node, env):
        result = []
        def run_loop(idx, scope):
            if idx >= len(node.loops):
                result.append(self.evaluate(node.element_expr, scope))
                return
            var_name, iterable_expr, filter_expr = node.loops[idx]
            iterable = self.evaluate(iterable_expr, scope)
            for item in iterable:
                scope.variables[var_name] = item
                if filter_expr is not None and not is_truthy(self.evaluate(filter_expr, scope)):
                    continue
                run_loop(idx + 1, scope)
        scope = Environment(parent=env)
        run_loop(0, scope)
        return result
    def _eval_dict_comp(self, node, env):
        result = {}
        def run_loop(idx, scope):
            if idx >= len(node.loops):
                k = self.evaluate(node.key_expr, scope)
                v = self.evaluate(node.value_expr, scope)
                result[k] = v
                return
            var_name, iterable_expr, filter_expr = node.loops[idx]
            iterable = self.evaluate(iterable_expr, scope)
            for item in iterable:
                scope.variables[var_name] = item
                if filter_expr is not None and not is_truthy(self.evaluate(filter_expr, scope)):
                    continue
                run_loop(idx + 1, scope)
        scope = Environment(parent=env)
        run_loop(0, scope)
        return result
    def _eval_super(self, node, env):
        # 'super' resolves to the class's parent in an instance-method scope.
        inst = env.get('self') if env.has('self') else None
        if not isinstance(inst, PyLuaInstance):
            raise RuntimeError_("super outside method", node.line, node.col)
        return SuperProxy(inst)
    def _eval_assignment(self, node, env):
        values = [self.evaluate(v, env) for v in node.values]
        # a, b = single_tuple_value  -> unpack across targets
        if (len(node.targets) > 1 and len(values) == 1
                and isinstance(values[0], (tuple, list))):
            unpacked = list(values[0])
            for i, target in enumerate(node.targets):
                value = unpacked[i] if i < len(unpacked) else None
                self._assign(target, value, env)
            return None
        for i, target in enumerate(node.targets):
            value = values[i] if i < len(values) else None
            self._assign(target, value, env)
        return None
    def _assign(self, target, value, env):
        if isinstance(target, Identifier):
            env.define(target.name, value); return
        if isinstance(target, MemberAccess):
            obj = self.evaluate(target.obj, env)
            if isinstance(obj, PyLuaInstance):
                obj.set_member(target.member, value); return
            try:
                setattr(obj, target.member, value); return
            except AttributeError:
                raise AttributeError_(f"cannot set attribute '{target.member}'", target.line, target.col)
        if isinstance(target, IndexAccess):
            obj = self.evaluate(target.obj, env)
            idx = self.evaluate(target.index, env)
            obj[idx] = value; return
        if isinstance(target, SliceAccess):
            obj = self.evaluate(target.obj, env)
            start = self.evaluate(target.start, env) if target.start is not None else None
            stop = self.evaluate(target.stop, env) if target.stop is not None else None
            step = self.evaluate(target.step, env) if target.step is not None else None
            obj[start:stop:step] = value; return
        if isinstance(target, TupleLiteral):
            for t, v in zip(target.elements, value):
                self._assign(t, v, env)
            return
        if isinstance(target, ListLiteral):
            for t, v in zip(target.elements, value):
                self._assign(t, v, env)
            return
        raise TypeError_(f"cannot assign to {type(target).__name__}")
    def _eval_compound_assignment(self, node, env):
        value = self.evaluate(node.value, env)
        if isinstance(node.target, Identifier):
            current = env.get(node.target.name)
            result = self._apply_binop(node.op, current, value, node)
            env.define(node.target.name, result); return None
        if isinstance(node.target, MemberAccess):
            obj = self.evaluate(node.target.obj, env)
            current = self._eval_member_access(node.target, env)
            result = self._apply_binop(node.op, current, value, node)
            if isinstance(obj, PyLuaInstance): obj.set_member(node.target.member, result)
            else: setattr(obj, node.target.member, result)
            return None
        if isinstance(node.target, IndexAccess):
            obj = self.evaluate(node.target.obj, env)
            idx = self.evaluate(node.target.index, env)
            current = obj[idx]
            result = self._apply_binop(node.op, current, value, node)
            obj[idx] = result; return None
        raise TypeError_(f"cannot compound-assign to {type(node.target).__name__}")
    def _apply_binop(self, op, l, r, node):
        try:
            if op == '+': return l + r
            if op == '-': return l - r
            if op == '*': return l * r
            if op == '/': return l / r
            if op == '//': return l // r
            if op == '%': return l % r
        except TypeError as e:
            raise TypeError_(str(e), node.line, node.col)
        except ZeroDivisionError as e:
            raise ZeroDivisionError_(str(e), node.line, node.col)
    def _eval_expr_statement(self, node, env):
        return self.evaluate(node.expr, env)
    def _eval_if(self, node, env):
        if is_truthy(self.evaluate(node.condition, env)):
            self._execute_block(node.then_body, env); return None
        for cond, body in node.elseif_clauses:
            if is_truthy(self.evaluate(cond, env)):
                self._execute_block(body, env); return None
        if node.else_body is not None:
            self._execute_block(node.else_body, env)
        return None
    def _eval_while(self, node, env):
        while is_truthy(self.evaluate(node.condition, env)):
            try:
                self._execute_block(node.body, env)
            except BreakSignal:
                break
            except ContinueSignal:
                continue
        return None
    def _eval_for_collection(self, node, env):
        iterable = self.evaluate(node.iterable, env)
        # FOR k, v IN dict -> iterate dict.items()
        if len(node.var_names) == 2 and isinstance(iterable, dict):
            iterable = iterable.items()
        for item in iterable:
            if len(node.var_names) == 1:
                env.variables[node.var_names[0]] = item
            else:
                k, v = item
                env.variables[node.var_names[0]] = k
                env.variables[node.var_names[1]] = v
            try:
                self._execute_block(node.body, env)
            except BreakSignal:
                break
            except ContinueSignal:
                continue
        return None
    def _eval_for_numeric(self, node, env):
        start = self.evaluate(node.start, env)
        end = self.evaluate(node.end, env)
        step = self.evaluate(node.step, env) if node.step is not None else 1
        if step == 0: raise ValueError_("for step must not be zero")
        i = start
        if step > 0:
            while i <= end:
                env.variables[node.var_name] = i
                try:
                    self._execute_block(node.body, env)
                except BreakSignal:
                    break
                except ContinueSignal:
                    i += step; continue
                i += step
        else:
            while i >= end:
                env.variables[node.var_name] = i
                try:
                    self._execute_block(node.body, env)
                except BreakSignal:
                    break
                except ContinueSignal:
                    i += step; continue
                i += step
        return None
    def _eval_break(self, node, env): raise BreakSignal()
    def _eval_continue(self, node, env): raise ContinueSignal()
    def _eval_return(self, node, env):
        value = self.evaluate(node.value, env) if node.value is not None else None
        raise ReturnSignal(value)
    def _eval_function_def(self, node, env):
        func = PyLuaFunction(name=node.name, params=node.params, param_defaults=node.param_defaults,
                             star_param=node.star_param, double_star_param=node.double_star_param,
                             body=node.body, env=env)
        func._evaluator = self
        func.is_async = node.is_async
        env.define(node.name, func)
        return func
    def _eval_class_def(self, node, env):
        parents = [self.evaluate(p, env) for p in node.parents]
        cls = PyLuaClass(name=node.name, parents=parents)
        cls._evaluator = self
        for method_node in node.methods:
            method_func = PyLuaFunction(name=method_node.name, params=method_node.params,
                                        param_defaults=method_node.param_defaults,
                                        star_param=method_node.star_param,
                                        double_star_param=method_node.double_star_param,
                                        body=method_node.body, env=env)
            method_func._evaluator = self
            method_func.is_async = method_node.is_async
            cls.methods[method_node.name] = method_func
        class_env = Environment(parent=env)
        for name, assign_node in node.class_assignments:
            if name == "__body__":
                try:
                    self.evaluate(assign_node, class_env)
                except Exception:
                    pass
            else:
                cls.methods[name] = self.evaluate(assign_node, class_env)
        env.define(node.name, cls)
        return cls
    def _instantiate_class(self, cls, args, kwargs, env):
        inst = PyLuaInstance(cls)
        init_method = cls.get_method('new')
        if init_method is not None:
            self._call_pylua_function(init_method, args, kwargs, init_method.env, instance=inst)
        return inst
    def _call_pylua_function(self, func, args, kwargs, call_env, instance=None, this_class=None):
        frame_name = func.name
        self._call_stack.append({'name': frame_name, 'filename': '<pylua>', 'line': 0})
        try:
            func_env = Environment(parent=func.env)
            if instance is not None:
                func_env.variables['self'] = instance
            if this_class is not None:
                func_env.variables['cls'] = this_class
            # Bind args
            params = func.params
            defaults = func.param_defaults
            n = len(params)
            for i, p in enumerate(params):
                if i < len(args):
                    func_env.variables[p] = args[i]
                elif p in kwargs:
                    func_env.variables[p] = kwargs[p]
                elif p in defaults:
                    func_env.variables[p] = self.evaluate(defaults[p], func.env)
                else:
                    raise TypeError_(f"{func.name}() missing required argument: '{p}'")
            # *args
            if func.star_param is not None:
                func_env.variables[func.star_param] = tuple(args[n:])
            # **kwargs
            if func.double_star_param is not None:
                consumed = set(params)
                extra = {k: v for k, v in kwargs.items() if k not in consumed}
                func_env.variables[func.double_star_param] = extra
            try:
                self._execute_block(func.body, func_env)
            except ReturnSignal as rs:
                return rs.value
            return None
        finally:
            self._call_stack.pop()
    def _execute_block(self, statements, env):
        for stmt in statements:
            self.evaluate(stmt, env)
    def _eval_switch(self, node, env):
        subject = self.evaluate(node.expr, env)
        for case_values, body in node.cases:
            if self._case_matches(subject, case_values, env):
                self._execute_block(body, env); return None
        if node.default_body is not None:
            self._execute_block(node.default_body, env)
        return None
    def _case_matches(self, subject, case_values, env):
        if isinstance(case_values, CaseValueList):
            return any(subject == self.evaluate(v, env) for v in case_values.values)
        if isinstance(case_values, CaseRange):
            start = self.evaluate(case_values.start, env)
            end = self.evaluate(case_values.end, env)
            return start <= subject <= end
        return subject == self.evaluate(case_values, env)
    def _eval_try(self, node, env):
        try:
            try:
                self._execute_block(node.try_body, env)
            except Exception as exc:
                handled = False
                for exc_type_name, var_name, body in node.catch_clauses:
                    exc_cls = EXCEPTION_TYPES.get(exc_type_name)
                    if exc_cls is None:
                        try:
                            cand = env.get(exc_type_name)
                            if isinstance(cand, type) and issubclass(cand, BaseException):
                                exc_cls = cand
                        except NameError:
                            pass
                    if exc_cls is None:
                        raise NameError_(f"unknown exception type: {exc_type_name}")
                    # CATCH Exception (PyLuaException) also matches raw Python
                    # exceptions from interop (e.g. basic.ParseError); loop
                    # control-flow signals are never user-catchable.
                    match_cls = Exception if exc_cls is PyLuaException else exc_cls
                    if (isinstance(exc, match_cls)
                            and not isinstance(exc, (BreakSignal, ContinueSignal,
                                                     ReturnSignal))):
                        # Execute catch body in the enclosing env so that
                        # assignments (e.g. `caught = TRUE`) are visible
                        # after the TRY block. Save/restore var_name to
                        # avoid leaking `e` into the enclosing scope.
                        saved = None; had_saved = False
                        if var_name is not None:
                            if var_name in env.variables:
                                saved = env.variables[var_name]; had_saved = True
                            env.variables[var_name] = exc
                        try:
                            self._execute_block(body, env)
                        finally:
                            if var_name is not None:
                                if had_saved:
                                    env.variables[var_name] = saved
                                else:
                                    env.variables.pop(var_name, None)
                        handled = True
                        break
                if not handled:
                    raise
        finally:
            if node.finally_body is not None:
                self._execute_block(node.finally_body, env)
        return None
    def _eval_raise(self, node, env):
        exc = self.evaluate(node.exception_expr, env)
        if isinstance(exc, BaseException):
            try:
                exc.error_code = "E5000"
            except Exception:
                pass
            raise exc
        if isinstance(exc, type) and issubclass(exc, BaseException):
            try:
                raise exc()
            except TypeError:
                exc_inst = exc('')
                exc_inst.error_code = "E5000"
                raise exc_inst
        raise PyLuaException(str(exc))
    def _eval_import(self, node, env):
        import importlib
        mod = importlib.import_module(node.module_path)
        if node.alias is not None:
            env.define(node.alias, mod)
        else:
            # Bind top-level package name for dotted import, plus proxy if needed
            top = node.module_path.split('.')[0]
            if '.' in node.module_path:
                env.define(top, ModuleProxy(top))
            else:
                env.define(top, mod)
        return mod
    def _eval_from_import(self, node, env):
        import importlib
        mod = importlib.import_module(node.module_path)
        for name, alias in node.names:
            if hasattr(mod, name):
                env.define(alias or name, getattr(mod, name))
            else:
                raise ImportError_(f"cannot import name '{name}' from '{node.module_path}'")
        return None
    def _eval_assert(self, node, env):
        if not is_truthy(self.evaluate(node.expr, env)):
            msg = self.evaluate(node.msg, env) if node.msg is not None else "assertion failed"
            raise AssertionError_(str(msg))
        return None
    def _eval_pass(self, node, env): return None
    def _eval_await(self, node, env):
        value = self.evaluate(node.expr, env)
        # A STRING naming a background task (TASK_RUN) awaits that task.
        if isinstance(value, str):
            with _TASKS_LOCK:
                known = value in _TASKS
            if known:
                return _bi_await(value)
        # Resolve awaitable: if it's a coroutine, run it to completion.
        if asyncio.iscoroutine(value):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                # Already inside a loop: schedule and run via a new task's result.
                # Since the interpreter body runs synchronously, we cannot block
                # the running loop; raise to signal misuse rather than deadlock.
                raise RuntimeError_("AWAIT inside an active asyncio event loop is not supported")
            return asyncio.run(value)
        return value

# ==================== EXTENDED BUILTINS (SEPL-adapted) ====================
import sqlite3 as _sqlite3
import shutil as _shutil
import datetime as _datetime
import re as _re_mod

_db_connections = {}
_db_current = {"conn": None, "path": None}


def _assert_sql_ident(name):
    s = str(name)
    if not _re_mod.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s):
        raise ValueError_(f"invalid SQL identifier: {name!r}")
    return s


def _db_get(path):
    key = os.path.abspath(str(path))
    conn = _db_connections.get(key)
    if conn is None:
        # check_same_thread=False: event callbacks (wx/web) run on threads
        # other than the one that opened the DB; sqlite3 serializes access.
        conn = _sqlite3.connect(str(path), check_same_thread=False)
        conn.row_factory = _sqlite3.Row
        _db_connections[key] = conn
    _db_current["conn"] = conn
    _db_current["path"] = key
    return conn


def _db_conn():
    if _db_current["conn"] is None:
        raise RuntimeError_("no database open (use OPEN_DATABASE first)")
    return _db_current["conn"]


def _bi_open_database(path):
    try:
        _db_get(path)
        return True
    except _sqlite3.Error as e:
        raise RuntimeError_(f"cannot open database {path}: {e}")


def _bi_db_close(path=None):
    key = os.path.abspath(str(path)) if path is not None else _db_current["path"]
    if key is None:
        return False
    conn = _db_connections.pop(key, None)
    if conn is None:
        return False
    try:
        conn.close()
    except Exception:
        pass
    if _db_current["path"] == key:
        _db_current["conn"] = None
        _db_current["path"] = None
    return True


def _bi_db_execute(sql, *params):
    conn = _db_conn()
    cur = conn.execute(str(sql), list(params))
    conn.commit()
    return cur.rowcount if cur.rowcount is not None and cur.rowcount > 0 else 0


def _bi_db_query(sql, *params):
    conn = _db_conn()
    cur = conn.execute(str(sql), list(params))
    return [dict(row) for row in cur.fetchall()]


def _bi_db_insert(table, values):
    if not isinstance(values, dict) or not values:
        raise ValueError_("DB_INSERT needs a non-empty dict of column values")
    cols = [_assert_sql_ident(c) for c in values.keys()]
    _assert_sql_ident(table)
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
    cur = _db_conn().execute(sql, list(values.values()))
    _db_conn().commit()
    return cur.lastrowid


def _bi_db_add_column(table, name, coltype="TEXT"):
    _assert_sql_ident(table)
    _assert_sql_ident(name)
    t = str(coltype).upper()
    if t not in ("TEXT", "INTEGER", "REAL", "NUMERIC", "BLOB"):
        raise ValueError_(f"unsupported column type: {coltype!r}")
    conn = _db_conn()
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {t}")
    conn.commit()
    return True


def _bi_db_find(table, where=None, single=False):
    _assert_sql_ident(table)
    sql = f"SELECT * FROM {table}"
    params = []
    if where:
        if not isinstance(where, dict):
            raise ValueError_("DB_FIND where must be a dict of column values")
        if where:
            conds = []
            for k in where:
                conds.append(f"{_assert_sql_ident(k)} = ?")
            sql += " WHERE " + " AND ".join(conds)
            params = list(where.values())
    rows = [dict(r) for r in _db_conn().execute(sql, params).fetchall()]
    if single:
        return rows[0] if rows else None
    return rows


def _bi_db_update(table, values, where=None):
    if not isinstance(values, dict) or not values:
        raise ValueError_("DB_UPDATE needs a non-empty dict of new values")
    _assert_sql_ident(table)
    if where is not None and not isinstance(where, dict):
        raise ValueError_("DB_UPDATE where must be a dict of column values")
    set_sql = ", ".join(f"{_assert_sql_ident(k)} = ?" for k in values)
    where_sql = "1=1"
    params = list(values.values())
    if where and len(where) > 0:
        where_sql = " AND ".join(f"{_assert_sql_ident(k)} = ?" for k in where)
        params = params + list(where.values())
    cur = _db_conn().execute(f"UPDATE {table} SET {set_sql} WHERE {where_sql}", params)
    _db_conn().commit()
    return cur.rowcount


def _bi_db_delete(table, where=None):
    _assert_sql_ident(table)
    where_sql = "1=1"
    params = []
    if where:
        if not isinstance(where, dict):
            raise ValueError_("DB_DELETE where must be a dict of column values")
        where_sql = " AND ".join(f"{_assert_sql_ident(k)} = ?" for k in where)
        params = list(where.values())
    cur = _db_conn().execute(f"DELETE FROM {table} WHERE {where_sql}", params)
    _db_conn().commit()
    return cur.rowcount


def _bi_current_directory():
    return os.getcwd()


def _bi_change_directory(path):
    try:
        os.chdir(str(path))
        return True
    except OSError:
        return False


def _bi_file_exists(path):
    return os.path.exists(str(path))


def _bi_is_file(path):
    return os.path.isfile(str(path))


def _bi_is_directory(path):
    return os.path.isdir(str(path))


def _bi_file_size(path):
    try:
        return os.path.getsize(str(path))
    except OSError:
        return -1


def _bi_list_directory(path="."):
    try:
        return sorted(os.listdir(str(path)))
    except OSError:
        return []


def _bi_make_directory(path):
    try:
        os.makedirs(str(path), exist_ok=True)
        return True
    except OSError:
        return False


def _bi_remove_directory(path):
    try:
        os.rmdir(str(path))
        return True
    except OSError:
        return False


def _bi_copy_file(src, dst):
    try:
        _shutil.copy2(str(src), str(dst))
        return True
    except OSError:
        return False


def _bi_move_file(src, dst):
    try:
        _shutil.move(str(src), str(dst))
        return True
    except OSError:
        return False


def _bi_delete_file(path):
    try:
        os.remove(str(path))
        return True
    except OSError:
        return False


def _bi_split(value, sep):
    return str(value).split(str(sep))


def _bi_join(items, sep):
    return str(sep).join(str(x) for x in items)


def _bi_replace(value, old, new):
    return str(value).replace(str(old), str(new))


def _bi_trim(value):
    return str(value).strip()


def _bi_average(values):
    xs = [float(v) for v in values]
    if not xs:
        raise ValueError_("AVERAGE of an empty list")
    return sum(xs) / len(xs)


def _bi_is_numeric(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    try:
        float(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _days_in_month(y, m):
    nxt = _datetime.date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1)
    return (nxt - _datetime.timedelta(days=1)).day


def _bi_now():
    return _datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _bi_today():
    return _datetime.date.today().isoformat()


def _parse_iso_date(value):
    s = str(value)
    try:
        return _datetime.date.fromisoformat(s)
    except ValueError:
        raise ValueError_(f"expected a YYYY-MM-DD date, got {value!r}")


def _bi_date_add(date_str, days=0, months=0):
    d = _parse_iso_date(date_str)
    months = int(months)
    if months:
        total = d.month - 1 + months
        y = d.year + total // 12
        m = total % 12 + 1
        d = d.replace(year=y, month=m, day=min(d.day, _days_in_month(y, m)))
    days = int(days)
    if days:
        d = d + _datetime.timedelta(days=days)
    return d.isoformat()


def _bi_date_diff(d1, d2):
    return (_parse_iso_date(d1) - _parse_iso_date(d2)).days


def _bi_date_format(date_str, fmt):
    return _parse_iso_date(date_str).strftime(str(fmt))



# ==================== BACKGROUND TASKS (SEPL/ABASIC-adapted) ====================
import threading as _threading
import queue as _queue_mod

_TASKS = {}
_TASKS_LOCK = _threading.RLock()
_TASK_CURRENT = _threading.local()
_MAIN_THREAD_DISPATCH = None


def set_main_thread_dispatch(fn):
    """Register a callable used to run callbacks on the GUI/main thread.

    gui.py installs a wx.CallAfter wrapper; without a GUI, callbacks run
    inline on whichever thread completes the task.
    """
    global _MAIN_THREAD_DISPATCH
    _MAIN_THREAD_DISPATCH = fn


def _run_on_main_thread(fn, *args):
    if _MAIN_THREAD_DISPATCH is not None:
        try:
            _MAIN_THREAD_DISPATCH(fn, *args)
            return
        except Exception:
            pass
    fn(*args)


class _TaskCancelled(Exception):
    pass


def _bi_task_state(task_id):
    with _TASKS_LOCK:
        state = _TASKS.get(str(task_id))
    if state is None:
        raise RuntimeError_(f"unknown task '{task_id}'")
    return state


def _start_task(evaluator, task_id, func, args):
    tid = str(task_id)
    with _TASKS_LOCK:
        old = _TASKS.get(tid)
        if old is not None and old.get("started") and not old["done"]:
            raise RuntimeError_(f"task '{tid}' is already running")
        if old is not None and not old.get("started"):
            state = old
            state["started"] = True
        else:
            state = {"done": False, "result": None, "error": None,
                     "cancel": _threading.Event(), "cancelled": False,
                     "handlers": [], "started": True}
            _TASKS[tid] = state

    def worker():
        _TASK_CURRENT.task_id = tid
        try:
            if evaluator is not None:
                result = evaluator._call_pylua_function(func, list(args), {}, func.env)
            else:
                result = func(*args)
            with _TASKS_LOCK:
                state["result"] = result
                state["done"] = True
            _task_fire(tid, "DONE", result)
        except _TaskCancelled:
            with _TASKS_LOCK:
                state["error"] = "cancelled"
                state["cancelled"] = True
                state["done"] = True
            _task_fire(tid, "ERROR", "cancelled")
        except BaseException as e:
            with _TASKS_LOCK:
                state["error"] = str(e)
                state["done"] = True
            _task_fire(tid, "ERROR", str(e))

    try:
        thread = _threading.Thread(target=worker, daemon=True)
        state["thread"] = thread
        thread.start()
    except (RuntimeError, OSError) as e:
        with _TASKS_LOCK:
            _TASKS.pop(tid, None)
        raise RuntimeError_(f"TASK_RUN: cannot start thread: {e}")
    return tid


def _task_fire(task_id, event, value):
    with _TASKS_LOCK:
        state = _TASKS.get(task_id)
        if state is None:
            return
        handlers = list(state["handlers"])
    for event_name, handler in handlers:
        if event_name == event and handler is not None:
            _run_on_main_thread(handler, value)


def _bi_task_result(task_id):
    state = _bi_task_state(task_id)
    if not state["done"]:
        raise RuntimeError_(f"task '{task_id}' is still running")
    return state["result"]


def _bi_task_error(task_id):
    state = _bi_task_state(task_id)
    return state["error"]


def _bi_task_done(task_id):
    return bool(_bi_task_state(task_id)["done"])


def _bi_task_running(task_id):
    return not bool(_bi_task_state(task_id)["done"])


def _bi_task_cancel(task_id):
    state = _bi_task_state(task_id)
    state["cancel"].set()
    return True


def _bi_task_cancelled(task_id):
    return bool(_bi_task_state(task_id)["cancelled"])


import time as _time


def _bi_task_yield():
    task_id = getattr(_TASK_CURRENT, "task_id", None)
    if task_id is None:
        return
    with _TASKS_LOCK:
        state = _TASKS.get(task_id)
        cancelled = state is not None and state["cancel"].is_set()
    if cancelled:
        raise _TaskCancelled()
    _time.sleep(0.005)


def _wait(seconds=1.0):
    try:
        _time.sleep(max(0.0, float(seconds)))
    except (TypeError, ValueError):
        _time.sleep(1.0)


def _bi_wait(seconds=1.0):
    _wait(seconds)


def _bi_waitms(ms):
    try:
        _time.sleep(max(0.0, float(ms)) / 1000.0)
    except (TypeError, ValueError):
        pass


def _bi_task_wait(task_id, seconds=30.0):
    state = _bi_task_state(task_id)
    thread = state.get("thread")
    if thread is None:
        return bool(state["done"])
    thread.join(max(0.0, float(seconds)))
    return bool(state["done"])


def _bi_await(task_id, seconds=300.0):
    state = _bi_task_state(task_id)
    thread = state.get("thread")
    if thread is not None:
        thread.join(max(0.0, float(seconds)))
    if not state["done"]:
        raise RuntimeError_(f"task '{task_id}' did not finish within {seconds}s")
    if state["error"] is not None:
        raise RuntimeError_(f"task '{task_id}' failed: {state['error']}")
    return state["result"]


def _bi_task_on(task_id, event, handler):
    ev = str(event).upper()
    if ev not in ("DONE", "ERROR"):
        raise ValueError_(f"TASK_ON event must be DONE or ERROR, not {event!r}")
    with _TASKS_LOCK:
        state = _TASKS.get(str(task_id))
        if state is None:
            state = {"done": False, "result": None, "error": None,
                     "cancel": _threading.Event(), "cancelled": False,
                     "handlers": [], "started": False}
            _TASKS[str(task_id)] = state
        state["handlers"] = state["handlers"] + [(ev, handler)]
        fire_now = state["done"]
        value = state["result"] if ev == "DONE" else state["error"]
        matches = (ev == "DONE" and state["error"] is None) or \
                  (ev == "ERROR" and state["error"] is not None)
    if fire_now and matches and callable(handler):
        _run_on_main_thread(handler, value)
    return True


def _bi_task_count():
    with _TASKS_LOCK:
        return sum(1 for s in _TASKS.values() if not s["done"])


# ==================== HTTP (ABASIC-adapted) ====================
import urllib.request as _urllib_request
import urllib.error as _urllib_error


def _http_options(options):
    opts = {"timeout": 30.0, "headers": {}, "body": None}
    if options:
        if not isinstance(options, dict):
            raise ValueError_("HTTP options must be a DICT")
        if "TIMEOUT" in options:
            opts["timeout"] = float(options["TIMEOUT"])
        if "HEADERS" in options and options["HEADERS"]:
            if not isinstance(options["HEADERS"], dict):
                raise ValueError_("HTTP HEADERS option must be a DICT")
            opts["headers"] = {str(k): str(v) for k, v in options["HEADERS"].items()}
        if "BODY" in options:
            opts["body"] = options["BODY"]
    return opts


def _http_request_raw(method, url, options):
    opts = _http_options(options)
    data = None
    headers = dict(opts["headers"])
    body = opts["body"]
    if body is not None:
        if isinstance(body, dict):
            data = _json_mod.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode("utf-8")
    request = _urllib_request.Request(str(url), data=data, headers=headers,
                                      method=str(method).upper())
    try:
        with _urllib_request.urlopen(request, timeout=opts["timeout"]) as resp:
            payload = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp_headers, payload, resp.geturl()
    except _urllib_error.HTTPError as e:
        payload = e.read()
        resp_headers = {k.lower(): v for k, v in (e.headers or {}).items()}
        return e.code, resp_headers, payload, url
    except (OSError, ValueError, _urllib_error.URLError) as e:
        raise RuntimeError_(f"HTTP {method} {url} failed: {e}")


def _bi_http_get(url, options=None):
    status, headers, payload, _ = _http_request_raw("GET", url, options)
    if status >= 400:
        raise RuntimeError_(f"HTTP GET {url} returned status {status}")
    return payload.decode("utf-8", errors="replace")


def _bi_http_post(url, body=None, options=None):
    status, headers, payload, _ = _http_request_raw("POST", url, options)
    if status >= 400:
        raise RuntimeError_(f"HTTP POST {url} returned status {status}")
    return payload.decode("utf-8", errors="replace")


def _bi_http_request(method, url, options=None):
    status, headers, payload, final_url = _http_request_raw(method, url, options)
    return {"status": status, "headers": headers,
            "body": payload.decode("utf-8", errors="replace"), "url": final_url}


def _bi_http_download(url, path, options=None):
    status, headers, payload, _ = _http_request_raw("GET", url, options)
    if status >= 400:
        raise RuntimeError_(f"HTTP GET {url} returned status {status}")
    with open(str(path), "wb") as fh:
        fh.write(payload)
    return len(payload)


# ==================== CONFIG (persistent per-user settings) ====================
_CONFIG_STATE = {"app": None, "data": None, "path": None}


def _config_path(app):
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "pybasic", str(app) + ".json")


def _config_load():
    path = _CONFIG_STATE["path"]
    if path is not None and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                _CONFIG_STATE["data"] = _json_mod.load(fh)
        except (OSError, ValueError):
            _CONFIG_STATE["data"] = {}
    else:
        _CONFIG_STATE["data"] = {}


def _config_save():
    path = _CONFIG_STATE["path"]
    if path is None:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        _json_mod.dump(_CONFIG_STATE["data"], fh, indent=2)


def _bi_config_use(app):
    _CONFIG_STATE["app"] = str(app)
    _CONFIG_STATE["path"] = _config_path(app)
    _config_load()
    return True


def _bi_config_set(key, value):
    if _CONFIG_STATE["app"] is None:
        raise RuntimeError_("no config store selected (use CONFIG_USE first)")
    _CONFIG_STATE["data"][str(key)] = value
    _config_save()
    return True


def _bi_config_get(key, default=None):
    if _CONFIG_STATE["app"] is None:
        raise RuntimeError_("no config store selected (use CONFIG_USE first)")
    return _CONFIG_STATE["data"].get(str(key), default)


def _bi_config_has(key):
    if _CONFIG_STATE["app"] is None:
        raise RuntimeError_("no config store selected (use CONFIG_USE first)")
    return str(key) in _CONFIG_STATE["data"]


def _bi_config_delete(key):
    if _CONFIG_STATE["app"] is None:
        raise RuntimeError_("no config store selected (use CONFIG_USE first)")
    existed = str(key) in _CONFIG_STATE["data"]
    if existed:
        _CONFIG_STATE["data"].pop(str(key))
        _config_save()
    return existed


# ==================== PROCESSES ====================
import subprocess as _subprocess

_PROC_JOBS = {}
_PROC_LOCK = _threading.RLock()


def _proc_cmd(cmd, args):
    return [str(cmd)] + [str(a) for a in (args or [])]


def _bi_process_output(cmd, args=None, timeout=120.0):
    try:
        result = _subprocess.run(_proc_cmd(cmd, args),
                                 capture_output=True, text=True,
                                 timeout=float(timeout))
        return result.stdout
    except _subprocess.TimeoutExpired:
        raise RuntimeError_(f"PROCESS_OUTPUT timed out after {timeout}s")
    except OSError as e:
        raise RuntimeError_(f"PROCESS_OUTPUT failed: {e}")


def _bi_process_run(cmd, args=None, timeout=120.0):
    try:
        result = _subprocess.run(_proc_cmd(cmd, args), timeout=float(timeout),
                                 stdout=_subprocess.DEVNULL,
                                 stderr=_subprocess.DEVNULL)
        return result.returncode
    except OSError as e:
        raise RuntimeError_(f"PROCESS_RUN failed: {e}")
    except OSError as e:
        raise RuntimeError_(f"PROCESS_RUN failed: {e}")


def _bi_process_start(cmd, args=None):
    try:
        proc = _subprocess.Popen(_proc_cmd(cmd, args),
                                 stdout=_subprocess.PIPE,
                                 stderr=_subprocess.STDOUT, text=True)
    except OSError as e:
        raise RuntimeError_(f"PROCESS_START failed: {e}")
    job_id = str(id(proc))
    lines = _queue_mod.Queue()

    def reader():
        try:
            for line in proc.stdout:
                lines.put(line.rstrip("\n"))
        except Exception:
            pass
        lines.put(None)

    _threading.Thread(target=reader, daemon=True).start()
    with _PROC_LOCK:
        _PROC_JOBS[job_id] = {"proc": proc, "lines": lines}
    return job_id


def _bi_process_done(job_id):
    with _PROC_LOCK:
        job = _PROC_JOBS.get(str(job_id))
    if job is None:
        raise RuntimeError_(f"unknown process job '{job_id}'")
    return job["proc"].poll() is not None


def _bi_process_readline(job_id):
    with _PROC_LOCK:
        job = _PROC_JOBS.get(str(job_id))
    if job is None:
        raise RuntimeError_(f"unknown process job '{job_id}'")
    try:
        return job["lines"].get_nowait()
    except _queue_mod.Empty:
        return None


def _bi_process_result(job_id, timeout=120.0):
    with _PROC_LOCK:
        job = _PROC_JOBS.get(str(job_id))
    if job is None:
        raise RuntimeError_(f"unknown process job '{job_id}'")
    try:
        return job["proc"].wait(timeout=float(timeout))
    except _subprocess.TimeoutExpired:
        raise RuntimeError_(f"PROCESS_RESULT timed out after {timeout}s")


# ==================== REGEX ====================
import re as _re2


def _bi_regex_match(pattern, text):
    return _re2.match(str(pattern), str(text)) is not None


def _bi_regex_find(pattern, text, group=0):
    m = _re2.search(str(pattern), str(text))
    if m is None:
        return None
    try:
        return m.group(int(group))
    except (IndexError, ValueError):
        raise ValueError_(f"REGEX_FIND: no group {group} in pattern")


def _bi_regex_findall(pattern, text):
    return _re2.findall(str(pattern), str(text))


def _bi_regex_replace(pattern, repl, text):
    return _re2.sub(str(pattern), str(repl), str(text))


# ==================== ZIP ====================
import zipfile as _zipfile


def _bi_zip_create(zip_path, file_path):
    if os.path.exists(str(zip_path)):
        os.remove(str(zip_path))
    with _zipfile.ZipFile(str(zip_path), "w", _zipfile.ZIP_DEFLATED) as z:
        z.write(str(file_path), os.path.basename(str(file_path)))
    return True


def _bi_zip_add(zip_path, file_path):
    with _zipfile.ZipFile(str(zip_path), "a", _zipfile.ZIP_DEFLATED) as z:
        z.write(str(file_path), os.path.basename(str(file_path)))
    return True


def _bi_zip_list(zip_path):
    with _zipfile.ZipFile(str(zip_path), "r") as z:
        return list(z.namelist())


def _bi_zip_extract(zip_path, folder):
    os.makedirs(str(folder), exist_ok=True)
    with _zipfile.ZipFile(str(zip_path), "r") as z:
        z.extractall(str(folder))
    return True


# ==================== PASSWORD STRENGTH ====================
def _password_classes(pw):
    pw = str(pw)
    has_lower = any(c.islower() for c in pw)
    has_upper = any(c.isupper() for c in pw)
    has_digit = any(c.isdigit() for c in pw)
    has_other = any(not c.isalnum() for c in pw)
    return sum(1 for present in (has_lower, has_upper, has_digit, has_other) if present)


def _bi_password_strength(pw):
    pw = str(pw)
    if not pw:
        return 0
    score = min(40, len(pw) * 4) + (_password_classes(pw) - 1) * 20
    return min(100, score)


def _bi_password_label(pw):
    score = _bi_password_strength(pw)
    if score >= 85:
        return "VERY STRONG"
    if score >= 65:
        return "STRONG"
    if score >= 45:
        return "MEDIUM"
    if score >= 25:
        return "WEAK"
    return "VERY WEAK"


def _bi_password_valid(pw, min_length=8):
    pw = str(pw)
    if len(pw) < int(min_length):
        return False
    return _password_classes(pw) >= 3


# ==================== TYPE PREDICATES / CLASSIC NUMERIC & STRING BUILTINS ====
def _bi_is_null(value):
    return value is None


def _bi_is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _bi_is_string(value):
    return isinstance(value, str)


def _bi_is_boolean(value):
    return isinstance(value, bool)


def _bi_is_list(value):
    return isinstance(value, list)


def _bi_is_dict(value):
    return isinstance(value, dict)


def _bi_rnd(n=None):
    import random as _random
    if n is None:
        return _random.random()
    return _random.random() * float(n)


def _bi_sqr(x):
    import math as _math
    try:
        return _math.sqrt(float(x))
    except ValueError:
        raise ValueError_("SQR of a negative number")


def _bi_log(x):
    import math as _math
    try:
        return _math.log10(float(x))
    except ValueError:
        raise ValueError_("LOG of a non-positive number")


def _bi_ln(x):
    import math as _math
    try:
        return _math.log(float(x))
    except ValueError:
        raise ValueError_("LN of a non-positive number")


def _bi_left(text, n):
    return str(text)[:max(0, int(n))]


def _bi_right(text, n):
    s = str(text)
    n = max(0, int(n))
    return s[len(s) - n:] if n <= len(s) else s


def _bi_mid(text, start, length=None):
    s = str(text)
    start = int(start)
    if start < 1:
        raise ValueError_("MID start is 1-based")
    if length is None:
        return s[start - 1:]
    return s[start - 1:start - 1 + max(0, int(length))]


def _bi_instr(text, sub, start=1):
    idx = str(text).find(str(sub), max(0, int(start) - 1))
    return idx + 1 if idx >= 0 else 0


def _bi_upper(text):
    return str(text).upper()


def _bi_lower(text):
    return str(text).lower()


# ==================== WEBSOCKET CLIENT (ABASIC-adapted) ====================
import socket as _socket
import struct as _struct
import base64 as _base64

_WSOCKETS = {}
_WSOCK_LOCK = _threading.RLock()


def _ws_parse_url(url):
    m = _re2.match(r"^(ws|wss)://([^/:]+)(?::(\d+))?(/.*)?$", str(url))
    if not m:
        raise ValueError_(f"invalid websocket URL: {url!r}")
    scheme, host, port, path = m.groups()
    secure = scheme == "wss"
    return secure, host, int(port or (443 if secure else 80)), path or "/"


def _ws_recv_exact(sock, count):
    chunks = b""
    while len(chunks) < count:
        chunk = sock.recv(count - len(chunks))
        if not chunk:
            raise ConnectionError("websocket closed by peer")
        chunks += chunk
    return chunks


def _ws_read_frame(sock):
    header = _ws_recv_exact(sock, 2)
    opcode = header[0] & 0x0F
    length = header[1] & 0x7F
    if length == 126:
        length = _struct.unpack(">H", _ws_recv_exact(sock, 2))[0]
    elif length == 127:
        length = _struct.unpack(">Q", _ws_recv_exact(sock, 8))[0]
    payload = _ws_recv_exact(sock, length) if length else b""
    return opcode, payload


def _bi_wsocket_open(name, url):
    name = str(name)
    secure, host, port, path = _ws_parse_url(url)
    try:
        sock = _socket.create_connection((host, port), timeout=10)
        if secure:
            import ssl as _ssl
            sock = _ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        key = _base64.b64encode(os.urandom(16)).decode()
        handshake = ("GET " + path + " HTTP/1.1\r\n"
                     "Host: " + host + ":" + str(port) + "\r\n"
                     "Upgrade: websocket\r\n"
                     "Connection: Upgrade\r\n"
                     "Sec-WebSocket-Key: " + key + "\r\n"
                     "Sec-WebSocket-Version: 13\r\n\r\n")
        sock.sendall(handshake.encode())
        response = b""
        while "\r\n\r\n" not in response.decode("latin-1"):
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("handshake aborted")
            response += chunk
        head = response.decode("latin-1").split("\r\n\r\n", 1)[0]
        if " 101 " not in head.splitlines()[0] + " ":
            raise ConnectionError("handshake rejected: " + head.splitlines()[0])
        rest = response.split(b"\r\n\r\n", 1)[1]
        with _WSOCK_LOCK:
            _WSOCKETS[name] = {"sock": sock, "buffer": rest, "open": True}
        return True
    except (OSError, ConnectionError, ImportError) as e:
        raise RuntimeError_(f"WSOCKET.OPEN failed: {e}")


def _bi_wsocket_send(name, text):
    with _WSOCK_LOCK:
        ws = _WSOCKETS.get(str(name))
    if ws is None or not ws["open"]:
        raise RuntimeError_(f"websocket '{name}' is not open")
    payload = str(text).encode("utf-8")
    header = bytes([0x81])
    n = len(payload)
    if n < 126:
        header += bytes([0x80 | n])
    elif n < 65536:
        header += bytes([0x80 | 126]) + _struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + _struct.pack(">Q", n)
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    try:
        ws["sock"].sendall(header + mask + masked)
    except OSError as e:
        ws["open"] = False
        raise RuntimeError_(f"WSOCKET.SEND failed: {e}")
    return True


def _bi_wsocket_recv(name, timeout=30.0):
    with _WSOCK_LOCK:
        ws = _WSOCKETS.get(str(name))
    if ws is None:
        raise RuntimeError_(f"websocket '{name}' is not open")
    sock = ws["sock"]
    sock.settimeout(max(0.0, float(timeout)))
    try:
        if ws["buffer"]:
            header2 = ws["buffer"][:2]
            ws["buffer"] = b""
            # parse buffered frame (rare); fall back to direct reads
            opcode = header2[0] & 0x0F
            length = header2[1] & 0x7F
            payload = _ws_recv_more(sock, length)
            return _ws_text(opcode, payload)
        opcode, payload = _ws_read_frame(sock)
        return _ws_text(opcode, payload)
    except ConnectionError:
        ws["open"] = False
        raise RuntimeError_(f"websocket '{name}' closed by peer")
    except _socket.timeout:
        return None


def _ws_recv_more(sock, count):
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("websocket closed by peer")
        data += chunk
    return data


def _ws_text(opcode, payload):
    if opcode == 0x8:
        raise ConnectionError("websocket closed by peer")
    if opcode == 0x9:
        return None
    return payload.decode("utf-8", errors="replace")


def _bi_wsocket_opened(name):
    with _WSOCK_LOCK:
        ws = _WSOCKETS.get(str(name))
    return bool(ws and ws["open"])


def _bi_wsocket_close(name):
    with _WSOCK_LOCK:
        ws = _WSOCKETS.pop(str(name), None)
    if ws is None:
        return False
    try:
        ws["sock"].close()
    except OSError:
        pass
    ws["open"] = False
    return True


def _bi_wsocket_count():
    with _WSOCK_LOCK:
        return sum(1 for ws in _WSOCKETS.values() if ws["open"])


# ==================== PRINT MODULE (reports + PDF) ====================
_PRINT_BUFFER = {"pages": [[]], "page": 0}


def _bi_print_text(line=""):
    _PRINT_BUFFER["pages"][_PRINT_BUFFER["page"]].append(str(line))
    return True


def _bi_print_pagebreak():
    _PRINT_BUFFER["pages"].append([])
    _PRINT_BUFFER["page"] += 1
    return True


def _bi_print_clear():
    _PRINT_BUFFER["pages"] = [[]]
    _PRINT_BUFFER["page"] = 0
    return True


def _pdf_escape(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _bi_print_pdfsave(path, title="Report"):
    pages = _PRINT_BUFFER["pages"]
    objects = []
    page_obj_ids = []
    content_obj_ids = []
    n_pages = max(1, len(pages))
    # object ids: 1=catalog, 2=pages, 3=font, then per page: content, page
    for i in range(n_pages):
        content_obj_ids.append(4 + i * 2)
        page_obj_ids.append(5 + i * 2)
    catalog_id = 1
    pages_id = 2
    font_id = 3
    objects.append((catalog_id, f"<< /Type /Catalog /Pages {pages_id} 0 R >>"))
    kids = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects.append((pages_id, f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>"))
    objects.append((font_id, "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"))
    for i, lines in enumerate(pages):
        y = 792 - 60
        parts = []
        for line in lines:
            parts.append("BT /F1 10 Tf 50 " + str(y) + " Td (" + _pdf_escape(line) + ") Tj ET")
            y -= 14
        stream = "\n".join(parts)
        objects.append((content_obj_ids[i],
                        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"))
        objects.append((page_obj_ids[i],
                        f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
                        f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                        f"/Contents {content_obj_ids[i]} 0 R >>"))
    import io as _io
    out = _io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = {}
    for obj_id, body in objects:
        offsets[obj_id] = out.tell()
        out.write(f"{obj_id} 0 obj\n{body}\nendobj\n".encode("latin-1", "replace"))
    xref_pos = out.tell()
    max_id = max(offsets)
    out.write(f"xref\n0 {max_id + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for obj_id in range(1, max_id + 1):
        out.write(f"{offsets.get(obj_id, 0):010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {max_id + 1} /Root {catalog_id} 0 R "
              f"/Info << /Title ({_pdf_escape(str(title))}) >> >>\n"
              f"startxref\n{xref_pos}\n%%EOF\n".encode("latin-1", "replace"))
    with open(str(path), "wb") as fh:
        fh.write(out.getvalue())
    return n_pages


# ==================== EXTENDED BUILTINS REGISTRY ====================
EXTENDED_BUILTINS = {
    'task_result': _bi_task_result, 'task_error': _bi_task_error,
    'task_done': _bi_task_done, 'task_running': _bi_task_running,
    'task_cancel': _bi_task_cancel, 'task_cancelled': _bi_task_cancelled,
    'task_wait': _bi_task_wait, 'task_count': _bi_task_count,
    'task_yield': _bi_task_yield, 'task_on': _bi_task_on,
    'wait': _bi_wait, 'waitms': _bi_waitms,
    'http_get': _bi_http_get, 'http_post': _bi_http_post,
    'http_request': _bi_http_request, 'http_download': _bi_http_download,
    'config_use': _bi_config_use, 'config_set': _bi_config_set,
    'config_get': _bi_config_get, 'config_has': _bi_config_has,
    'config_delete': _bi_config_delete,
    'process_output': _bi_process_output, 'process_run': _bi_process_run,
    'process_start': _bi_process_start, 'process_done': _bi_process_done,
    'process_readline': _bi_process_readline, 'process_result': _bi_process_result,
    'regex_match': _bi_regex_match, 'regex_find': _bi_regex_find,
    'regex_findall': _bi_regex_findall, 'regex_replace': _bi_regex_replace,
    'zip_create': _bi_zip_create, 'zip_add': _bi_zip_add,
    'zip_list': _bi_zip_list, 'zip_extract': _bi_zip_extract,
    'password_strength': _bi_password_strength, 'password_label': _bi_password_label,
    'password_valid': _bi_password_valid,
    'is_null': _bi_is_null, 'is_number': _bi_is_number,
    'is_string': _bi_is_string, 'is_boolean': _bi_is_boolean,
    'is_list': _bi_is_list, 'is_dict': _bi_is_dict,
    'rnd': _bi_rnd, 'sqr': _bi_sqr, 'log': _bi_log, 'ln': _bi_ln,
    'left': _bi_left, 'right': _bi_right, 'mid': _bi_mid,
    'instr': _bi_instr, 'upper': _bi_upper, 'lower': _bi_lower,
    'wsocket_open': _bi_wsocket_open, 'wsocket_send': _bi_wsocket_send,
    'wsocket_recv': _bi_wsocket_recv, 'wsocket_opened': _bi_wsocket_opened,
    'wsocket_close': _bi_wsocket_close, 'wsocket_count': _bi_wsocket_count,
    'print_text': _bi_print_text, 'print_pagebreak': _bi_print_pagebreak,
    'print_clear': _bi_print_clear, 'print_pdfsave': _bi_print_pdfsave,
    'open_database': _bi_open_database, 'db_close': _bi_db_close,
    'db_execute': _bi_db_execute, 'db_query': _bi_db_query,
    'db_insert': _bi_db_insert, 'db_add_column': _bi_db_add_column,
    'db_find': _bi_db_find, 'db_update': _bi_db_update,
    'db_delete': _bi_db_delete,
    'copy_file': _bi_copy_file, 'move_file': _bi_move_file,
    'delete_file': _bi_delete_file, 'make_directory': _bi_make_directory,
    'remove_directory': _bi_remove_directory, 'list_directory': _bi_list_directory,
    'file_size': _bi_file_size, 'file_exists': _bi_file_exists,
    'is_file': _bi_is_file, 'is_directory': _bi_is_directory,
    'current_directory': _bi_current_directory, 'change_directory': _bi_change_directory,
    'split': _bi_split, 'join': _bi_join, 'replace': _bi_replace,
    'trim': _bi_trim, 'average': _bi_average, 'is_numeric': _bi_is_numeric,
    'now': _bi_now, 'today': _bi_today, 'date_add': _bi_date_add,
    'date_diff': _bi_date_diff, 'date_format': _bi_date_format,
}

def _camel_alias(name):
    parts = name.split('_')
    return parts[0] + ''.join(p[:1].upper() + p[1:] for p in parts[1:] if p)


for _n, _f in list(EXTENDED_BUILTINS.items()):
    if '_' in _n:
        EXTENDED_BUILTINS.setdefault(_camel_alias(_n), _f)


# ==================== PROGRAM RUNNER ====================
def _chdir_to_script(filename):
    """Resolve relative paths (OPEN, saves, imports) against the script's
    own directory rather than the directory basic.py was launched from."""
    try:
        if filename and os.path.isfile(filename):
            os.chdir(os.path.dirname(os.path.abspath(filename)))
    except OSError:
        pass

def _try_gui_source(source, filename):
    """Run GUI-dialect scripts (IMPORT gui) through gui.run_gui, which
    preprocesses CREATE blocks.  Returns True when handled.  Used by
    run_source, run_and_report and the --jit CLI path -- the JIT has no
    CREATE preprocessor, so GUI scripts must always take this route."""
    if "IMPORT gui" not in source and "IMPORT GUI" not in source:
        return False
    # A 'w' filename tag (todow.txt, notepadw.txt, idew.txt, ...) marks an app
    # designed for the webgui: default to the web backend unless the user set
    # PYBASIC_GUI explicitly.  Done before importing gui, whose import-time
    # wx check would otherwise exit when wxPython is not installed.
    import os as _os
    if not (_os.environ.get("PYBASIC_GUI", "") or "").strip():
        _stem = _os.path.splitext(_os.path.basename(str(filename or "")))[0].lower()
        if len(_stem) > 1 and _stem.endswith("w"):
            _os.environ["PYBASIC_GUI"] = "web"
    try:
        import gui as _gui_mod
    except ImportError:
        return False
    _gui_mod.run_gui(source, filename=filename)
    return True


def hoist_definitions(stmts):
    """Split top-level statements into (definitions, rest).

    SUB / FUNCTION / CLASS definitions are executed first so the rest of
    the program (GUI trees, menu tables, start-up calls) can reference
    helpers defined later in the file.
    """
    defs = [s for s in stmts if isinstance(s, (FunctionDef, ClassDef))]
    rest = [s for s in stmts if not isinstance(s, (FunctionDef, ClassDef))]
    return defs, rest


def run_source(source, filename="<stdin>", evaluator=None):
    # Detect GUI scripts — they contain CREATE / END CREATE blocks that need
    # preprocessing before this parser can handle them. Delegate to gui.py.
    _chdir_to_script(filename)
    if _try_gui_source(source, filename):
        return evaluator or Evaluator()
    evaluator = evaluator or Evaluator()
    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()
    parser = Parser(tokens, filename, source)
    ast = parser.parse()
    env = Environment(parent=evaluator.global_env)
    evaluator._script_env = env
    try:
        defs, rest = hoist_definitions(ast)
        evaluator._execute_block(defs, env)
        evaluator._execute_block(rest, env)
    except ReturnSignal:
        pass
    return evaluator

def run_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        source = f.read()
    return run_source(source, filename=path)

# ==================== PRECOMPILED AST (--compile) ====================

import json as _json_mod
import dataclasses as _dataclasses

_AST_NODE_CLASS_REGISTRY = None
_AST_ENUM_REGISTRY = None


def _ensure_ast_registries():
    global _AST_NODE_CLASS_REGISTRY, _AST_ENUM_REGISTRY
    if _AST_NODE_CLASS_REGISTRY is None:
        _AST_NODE_CLASS_REGISTRY = {}
        _AST_ENUM_REGISTRY = {}
        for obj in list(globals().values()):
            if isinstance(obj, type):
                if obj is not Node and issubclass(obj, Node):
                    _AST_NODE_CLASS_REGISTRY[obj.__name__] = obj
                elif obj is not Enum and issubclass(obj, Enum):
                    _AST_ENUM_REGISTRY[obj.__name__] = obj


def _ast_to_json_value(value):
    if isinstance(value, Node):
        out = {"_node": type(value).__name__}
        for f in _dataclasses.fields(value):
            out[f.name] = _ast_to_json_value(getattr(value, f.name))
        return out
    if isinstance(value, StringPart):
        out = {"_dc": "StringPart"}
        for f in _dataclasses.fields(value):
            out[f.name] = _ast_to_json_value(getattr(value, f.name))
        return out
    if isinstance(value, tuple):
        return {"_tuple": [_ast_to_json_value(v) for v in value]}
    if isinstance(value, list):
        return [_ast_to_json_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _ast_to_json_value(v) for k, v in value.items()}
    if isinstance(value, Enum):
        return {"_enum": [type(value).__name__, value.name]}
    return value


def _json_value_to_ast(value):
    if isinstance(value, dict):
        if "_node" in value:
            cls = _AST_NODE_CLASS_REGISTRY.get(value["_node"])
            if cls is None:
                raise ValueError("Unknown AST node type: %r" % (value["_node"],))
            kwargs = {}
            for f in _dataclasses.fields(cls):
                if f.name in value:
                    kwargs[f.name] = _json_value_to_ast(value[f.name])
            return cls(**kwargs)
        if "_tuple" in value:
            return tuple(_json_value_to_ast(v) for v in value["_tuple"])
        if "_dc" in value:
            cls = globals().get(value["_dc"])
            if cls is None or not _dataclasses.is_dataclass(cls):
                raise ValueError("Unknown dataclass type: %r" % (value["_dc"],))
            kwargs = {}
            for f in _dataclasses.fields(cls):
                if f.name in value:
                    kwargs[f.name] = _json_value_to_ast(value[f.name])
            return cls(**kwargs)
        if "_enum" in value:
            ename, member = value["_enum"]
            return _AST_ENUM_REGISTRY[ename][member]
        return {k: _json_value_to_ast(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_value_to_ast(v) for v in value]
    return value


def serialize_ast(ast):
    """Serialize a PyBASIC AST to a JSON-safe structure."""
    _ensure_ast_registries()
    return _ast_to_json_value(ast)


def compile_source_to_json(source, filename="<stdin>"):
    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()
    parser = Parser(tokens, filename, source)
    ast = parser.parse()
    return {
        "_pybasic_ast": 1,
        "filename": filename,
        "ast": serialize_ast(ast),
    }


def compile_file(path, output=None):
    if output is None:
        base = path
        for ext in (".pyb", ".bas", ".txt"):
            if base.lower().endswith(ext):
                base = base[:-len(ext)]
                break
        output = base + ".ast.json"
    with open(path, "r", encoding="utf-8") as f:
        source = f.read()
    data = compile_source_to_json(source, os.path.basename(path))
    with open(output, "w", encoding="utf-8") as f:
        _json_mod.dump(data, f, indent=1)
    return output


def load_compiled_ast(path):
    with open(path, "r", encoding="utf-8") as f:
        data = _json_mod.load(f)
    if not isinstance(data, dict) or data.get("_pybasic_ast") != 1:
        raise ValueError("%s is not a PyBASIC compiled AST file" % path)
    _ensure_ast_registries()
    return _json_value_to_ast(data["ast"]), data.get("filename", path)


def run_precompiled(path, evaluator=None):
    ast, filename = load_compiled_ast(path)
    evaluator = evaluator or Evaluator()
    env = Environment(parent=evaluator.global_env)
    evaluator._script_env = env
    try:
        defs, rest = hoist_definitions(ast)
        evaluator._execute_block(defs, env)
        evaluator._execute_block(rest, env)
    except ReturnSignal:
        pass
    return evaluator


def run_and_report(source, path, use_jit=False):
    """Run source with the same top-level error reporting as the CLI."""
    _chdir_to_script(path)
    if not use_jit:
        evaluator = Evaluator()
    else:
        evaluator = None
    try:
        if _try_gui_source(source, path):
            return evaluator
        if use_jit:
            jit_run(source, path)
        else:
            run_source(source, filename=path, evaluator=evaluator)
    except LexerError as e:
        report_error("SyntaxError", e.message, line=e.line, col=e.col,
                     source=source, filename=path)
        sys.exit(1)
    except ParseError as e:
        report_error("SyntaxError", e.message, line=e.line, col=e.col,
                     source=source, filename=path)
        sys.exit(1)
    except PyLuaException as e:
        report_error(e.type_name, e.message, line=e.line, col=e.col,
                     source=source, filename=path,
                     call_stack=list(evaluator._call_stack) if evaluator else None)
        sys.exit(1)
    except NameError as e:
        report_error("NameError", str(e), source=source, filename=path)
        sys.exit(1)
    except Exception as e:
        report_error(type(e).__name__, str(e), source=source, filename=path,
                     exception=e)
        sys.exit(1)


# ==================== BUILD (--build zipapp) ====================

_ZIPAPP_MAIN_TEMPLATE = """\
import os
import sys
import zipfile

_ARCHIVE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ARCHIVE)
_parent = os.path.dirname(_ARCHIVE)
if _parent:
    os.chdir(_parent)

import basic

with zipfile.ZipFile(_ARCHIVE) as _z:
    _source = _z.read("program.pyb").decode("utf-8")

sys.argv = ["program.pyb"] + sys.argv[1:]
basic.run_and_report(_source, "program.pyb")
"""


def build_executable(script_path, output=None):
    import stat as _stat
    script_path = os.path.abspath(script_path)
    with open(script_path, "r", encoding="utf-8") as f:
        source = f.read()
    if output is None:
        base = os.path.splitext(os.path.basename(script_path))[0]
        output = os.path.join(os.path.dirname(script_path), base + ".pyz")
    with open(os.path.join(INTERPRETER_DIR, "basic.py"), "rb") as f:
        basic_src = f.read()
    gui_src = None
    if "IMPORT gui" in source or "IMPORT GUI" in source:
        gui_path = os.path.join(INTERPRETER_DIR, "gui.py")
        if os.path.isfile(gui_path):
            with open(gui_path, "rb") as f:
                gui_src = f.read()
    manifest = {
        "format": "pybasic-pyz",
        "version": 1,
        "program": os.path.basename(script_path),
        "gui": gui_src is not None,
    }
    with open(output, "wb") as f:
        f.write(b"#!/usr/bin/env python3\n")
        with _zipfile.ZipFile(f, "w", _zipfile.ZIP_DEFLATED) as z:
            z.writestr("__main__.py", _ZIPAPP_MAIN_TEMPLATE)
            z.writestr("program.pyb", source)
            z.writestr("basic.py", basic_src)
            if gui_src is not None:
                z.writestr("gui.py", gui_src)
            z.writestr("manifest.json", _json_mod.dumps(manifest, indent=1))
    mode = os.stat(output).st_mode
    os.chmod(output, mode | _stat.S_IXUSR | _stat.S_IXGRP | _stat.S_IXOTH)
    return output



def main():
    args = sys.argv[1:]
    if not args:
        print("Usage: python basic.py [--jit] <script.pyb>\n"
              "       python basic.py --compile <script.pyb> [-o out.ast.json]\n"
              "       python basic.py --build <script.pyb> [-o out.pyz]",
              file=sys.stderr)
        sys.exit(2)
    if args[0] == '--build':
        rest = args[1:]
        out = None
        if '-o' in rest:
            i = rest.index('-o')
            out = rest[i + 1] if i + 1 < len(rest) else None
            rest = rest[:i] + rest[i + 2:]
        if not rest:
            print("Usage: python basic.py --build <script.pyb> [-o out.pyz]",
                  file=sys.stderr)
            sys.exit(2)
        print("Built " + build_executable(rest[0], out))
        return
    if args[0] == '--compile':
        rest = args[1:]
        out = None
        if '-o' in rest:
            i = rest.index('-o')
            out = rest[i + 1] if i + 1 < len(rest) else None
            rest = rest[:i] + rest[i + 2:]
        if not rest:
            print("Usage: python basic.py --compile <script.pyb> [-o out.ast.json]",
                  file=sys.stderr)
            sys.exit(2)
        print("Compiled " + compile_file(rest[0], out))
        return
    use_jit = False
    if args[0] == '--jit':
        use_jit = True
        args = args[1:]
    if not args:
        print("Usage: python basic.py [--jit] <script.pyb>", file=sys.stderr)
        sys.exit(2)
    path = args[0]
    if path.endswith('.ast.json') and not use_jit:
        try:
            run_precompiled(path)
        except PyLuaException as e:
            report_error(e.type_name, e.message, line=e.line, col=e.col,
                         filename=path)
            sys.exit(1)
        except Exception as e:
            report_error(type(e).__name__, str(e), filename=path, exception=e)
            sys.exit(1)
        return
    try:
        source = open(path, 'r', encoding='utf-8').read()
    except OSError as e:
        print(f"Cannot read file: {e}", file=sys.stderr)
        sys.exit(1)
    _chdir_to_script(path)
    if _try_gui_source(source, path):
        return
    if use_jit:
        try:
            jit_run(source, path)
        except LexerError as e:
            report_error("SyntaxError", e.message, line=e.line, col=e.col,
                         source=source, filename=path)
            sys.exit(1)
        except ParseError as e:
            report_error("SyntaxError", e.message, line=e.line, col=e.col,
                         source=source, filename=path)
            sys.exit(1)
        except PyLuaException as e:
            report_error(e.type_name, e.message, line=e.line, col=e.col,
                         source=source, filename=path)
            sys.exit(1)
        except Exception as e:
            report_error(type(e).__name__, str(e), source=source, filename=path,
                         exception=e)
            sys.exit(1)
        return
    evaluator = Evaluator()
    try:
        run_source(source, filename=path, evaluator=evaluator)
    except LexerError as e:
        report_error("SyntaxError", e.message, line=e.line, col=e.col,
                     source=source, filename=path)
        sys.exit(1)
    except ParseError as e:
        report_error("SyntaxError", e.message, line=e.line, col=e.col,
                     source=source, filename=path)
        sys.exit(1)
    except PyLuaException as e:
        report_error(e.type_name, e.message, line=e.line, col=e.col,
                     source=source, filename=path,
                     call_stack=list(evaluator._call_stack))
        sys.exit(1)
    except NameError as e:
        report_error("NameError", str(e), source=source, filename=path)
        sys.exit(1)
    except Exception as e:
        report_error(type(e).__name__, str(e), source=source, filename=path,
                     exception=e)
        sys.exit(1)



# ==================== JIT COMPILER ====================
import ast as _jit_ast


class PyBasicToPythonCompiler:
    """Transpile PyBASIC AST to Python ast.Module."""

    def __init__(self):
        self.module_globals = set()
        self.known_classes = set()
        self._scope_stack = []
        self._function_scopes = {}

    def _set_pos(self, py_node, node):
        if hasattr(node, 'line') and node.line:
            py_node.lineno = node.line
        if hasattr(node, 'col') and node.col:
            py_node.col_offset = node.col
        return py_node

    def _synthetic_pos(self, py_node, node):
        py_node.lineno = getattr(node, 'line', 1) or 1
        py_node.col_offset = getattr(node, 'col', 0) or 0
        return py_node

    def _clamp_locations(self, node, min_line=1, min_col=0):
        if not isinstance(node, _jit_ast.AST):
            return node
        if hasattr(node, 'lineno'):
            if node.lineno is None or node.lineno < min_line:
                node.lineno = min_line
            if hasattr(node, 'end_lineno'):
                if node.end_lineno is None or node.end_lineno < node.lineno:
                    node.end_lineno = node.lineno
        if hasattr(node, 'col_offset'):
            if node.col_offset is None or node.col_offset < 0:
                node.col_offset = 0
            if hasattr(node, 'end_col_offset'):
                if node.end_col_offset is None:
                    node.end_col_offset = node.col_offset
                if hasattr(node, 'end_lineno') and hasattr(node, 'lineno'):
                    if (node.end_lineno == node.lineno
                            and node.end_col_offset < node.col_offset):
                        node.end_col_offset = node.col_offset
        child_min_line = node.lineno if hasattr(node, 'lineno') else min_line
        child_min_col = node.col_offset if hasattr(node, 'col_offset') else min_col
        for child in _jit_ast.iter_child_nodes(node):
            self._clamp_locations(child, child_min_line, child_min_col)
        return node

    def _flatten(self, stmts):
        out = []
        for s in stmts:
            if s:
                r = self.visit(s)
                if isinstance(r, list):
                    out.extend(r)
                else:
                    out.append(r)
        return out

    def _body(self, stmts, node):
        b = self._flatten(stmts)
        if not b:
            b = [self._synthetic_pos(_jit_ast.Pass(), node)]
        return b

    def visit(self, node):
        if node is None:
            return None
        m = 'visit_' + node.__class__.__name__
        return getattr(self, m, self._unsupported)(node)

    def _unsupported(self, node):
        raise RuntimeError(f"JIT: cannot compile node {node.__class__.__name__}")

    def _collect_class_names(self, stmts):
        for s in stmts or []:
            if isinstance(s, ClassDef):
                self.known_classes.add(s.name)
            if hasattr(s, '__dataclass_fields__'):
                for fname in s.__dataclass_fields__:
                    val = getattr(s, fname)
                    if isinstance(val, list):
                        self._collect_class_names(val)
                    elif isinstance(val, ClassDef):
                        self.known_classes.add(val.name)
            for attr in ('elseif_clauses', 'cases', 'catch_clauses'):
                v = getattr(s, attr, None)
                if isinstance(v, list):
                    for entry in v:
                        if isinstance(entry, tuple):
                            for item in entry:
                                if isinstance(item, list):
                                    self._collect_class_names(item)
                                elif isinstance(item, ClassDef):
                                    self.known_classes.add(item.name)

    def _collect_function_scopes(self, stmts):
        for s in stmts or []:
            self._visit_for_scopes(s)

    def _visit_for_scopes(self, node):
        if node is None:
            return
        if isinstance(node, FunctionDef):
            info = {'params': set(node.params), 'loop_vars': set(),
                    'assigned': set(), 'reads': set()}
            if node.star_param:
                info['params'].add(node.star_param)
            if node.double_star_param:
                info['params'].add(node.double_star_param)
            self._function_scopes[id(node)] = info
            self._collect_body_scopes(node.body, info)
            self._collect_body_reads(node.body, info)
            for s in node.body:
                self._visit_for_scopes(s)
            return
        if isinstance(node, ClassDef):
            for m in node.methods:
                self._visit_for_scopes(m)
            return
        for attr in ('then_body', 'else_body', 'try_body', 'finally_body',
                     'default_body', 'body'):
            v = getattr(node, attr, None)
            if isinstance(v, list):
                for s in v:
                    self._visit_for_scopes(s)
        for attr in ('elseif_clauses', 'catch_clauses'):
            v = getattr(node, attr, None)
            if isinstance(v, list):
                for e in v:
                    if isinstance(e, tuple) and len(e) >= 2:
                        body = e[-1]
                        if isinstance(body, list):
                            for s in body:
                                self._visit_for_scopes(s)
        cases = getattr(node, 'cases', None)
        if isinstance(cases, list):
            for _cv, body in cases:
                if isinstance(body, list):
                    for s in body:
                        self._visit_for_scopes(s)

    def _collect_body_scopes(self, stmts, info):
        for s in stmts or []:
            if s is None or isinstance(s, FunctionDef):
                continue
            if isinstance(s, Assignment):
                for t in s.targets:
                    if isinstance(t, Identifier):
                        info['assigned'].add(t.name)
            elif isinstance(s, CompoundAssignment):
                if isinstance(s.target, Identifier):
                    info['assigned'].add(s.target.name)
            elif isinstance(s, ForNumericStatement):
                info['loop_vars'].add(s.var_name)
            elif isinstance(s, ForCollectionStatement):
                for v in s.var_names:
                    info['loop_vars'].add(v)
            for attr in ('then_body', 'else_body', 'try_body', 'finally_body',
                         'default_body', 'body'):
                v = getattr(s, attr, None)
                if isinstance(v, list):
                    self._collect_body_scopes(v, info)
            for attr in ('elseif_clauses', 'catch_clauses'):
                v = getattr(s, attr, None)
                if isinstance(v, list):
                    for e in v:
                        if isinstance(e, tuple) and len(e) >= 2:
                            body = e[-1]
                            if isinstance(body, list):
                                self._collect_body_scopes(body, info)
            cases = getattr(s, 'cases', None)
            if isinstance(cases, list):
                for _cv, body in cases:
                    if isinstance(body, list):
                        self._collect_body_scopes(body, info)
    def _collect_body_reads(self, stmts, info):
        # Collect names that are READ in `stmts` BEFORE being assigned in
        # `stmts`. Those are the only names whose later assignment should
        # promote to the enclosing frame (matching the interpreter's
        # `_read_names` rule).
        seen = set(info.get('assigned', set()))
        # We intentionally ignore names already known to be assigned at the
        # outer function scope: those are handled by outer `assigned`.
        assigned_here = set()

        def walk_expr(n):
            if n is None:
                return
            if isinstance(n, Identifier):
                if n.name not in assigned_here:
                    info['reads'].add(n.name)
                return
            if hasattr(n, '__dataclass_fields__'):
                for fname in n.__dataclass_fields__:
                    val = getattr(n, fname)
                    if isinstance(val, list):
                        for it in val:
                            if hasattr(it, '__dataclass_fields__'):
                                walk_expr(it)
                    elif hasattr(val, '__dataclass_fields__'):
                        walk_expr(val)

        def walk_stmt(s):
            if s is None:
                return
            if isinstance(s, FunctionDef):
                return
            if isinstance(s, Assignment):
                # First visit the RHS as reads, then mark targets as assigned
                for v in s.values:
                    walk_expr(v)
                for t in s.targets:
                    if isinstance(t, Identifier):
                        assigned_here.add(t.name)
                    else:
                        walk_expr(t)
            elif isinstance(s, CompoundAssignment):
                # `x += 1` reads x then assigns x — so x is a read
                if isinstance(s.target, Identifier):
                    info['reads'].add(s.target.name)
                    assigned_here.add(s.target.name)
                else:
                    walk_expr(s.target)
                walk_expr(s.value)
            elif isinstance(s, ForNumericStatement):
                walk_expr(s.start)
                walk_expr(s.end)
                if s.step: walk_expr(s.step)
                assigned_here.add(s.var_name)
                for x in s.body: walk_stmt(x)
            elif isinstance(s, ForCollectionStatement):
                walk_expr(s.iterable)
                for v in s.var_names:
                    assigned_here.add(v)
                for x in s.body: walk_stmt(x)
            elif isinstance(s, IfStatement):
                walk_expr(s.condition)
                for x in s.then_body: walk_stmt(x)
                for cond, body in s.elseif_clauses:
                    walk_expr(cond)
                    for x in body: walk_stmt(x)
                if s.else_body:
                    for x in s.else_body: walk_stmt(x)
            elif isinstance(s, WhileStatement):
                walk_expr(s.condition)
                for x in s.body: walk_stmt(x)
            elif isinstance(s, ReturnStatement):
                if s.value is not None:
                    walk_expr(s.value)
            elif isinstance(s, ExprStatement):
                walk_expr(s.expr)
            elif isinstance(s, RaiseStatement):
                if s.exception_expr is not None:
                    walk_expr(s.exception_expr)
            elif isinstance(s, AssertStatement):
                walk_expr(s.expr)
                if s.msg is not None: walk_expr(s.msg)
            elif isinstance(s, SwitchStatement):
                walk_expr(s.expr)
                for cv, body in s.cases:
                    for x in body: walk_stmt(x)
                if s.default_body:
                    for x in s.default_body: walk_stmt(x)
            elif isinstance(s, TryStatement):
                for x in s.try_body: walk_stmt(x)
                for exc_type, var_name, body in s.catch_clauses:
                    if var_name:
                        assigned_here.add(var_name)
                    for x in body: walk_stmt(x)
                if s.finally_body:
                    for x in s.finally_body: walk_stmt(x)
            else:
                walk_expr(s)
        for s in stmts or []:
            walk_stmt(s)



    def compile_module(self, stmts):
        self.module_globals = set()
        def _scan(node):
            if node is None:
                return
            if isinstance(node, (FunctionDef, ClassDef)):
                if isinstance(node, ClassDef):
                    self.module_globals.add(node.name)
                return
            if isinstance(node, Assignment):
                for t in node.targets:
                    if isinstance(t, Identifier):
                        self.module_globals.add(t.name)
            elif isinstance(node, CompoundAssignment):
                if isinstance(node.target, Identifier):
                    self.module_globals.add(node.target.name)
            elif isinstance(node, ForNumericStatement):
                self.module_globals.add(node.var_name)
            elif isinstance(node, ForCollectionStatement):
                for v in node.var_names:
                    self.module_globals.add(v)
            elif isinstance(node, ImportStatement):
                parts = node.module_path.split('.')
                self.module_globals.add(node.alias or parts[0])
            elif isinstance(node, FromImportStatement):
                for n, a in node.names:
                    self.module_globals.add(a or n)
            if hasattr(node, '__dataclass_fields__'):
                for fname in node.__dataclass_fields__:
                    val = getattr(node, fname)
                    if isinstance(val, list):
                        for it in val:
                            if hasattr(it, '__dataclass_fields__'):
                                _scan(it)
                    elif hasattr(val, '__dataclass_fields__'):
                        _scan(val)
        for s in stmts:
            _scan(s)
        self.known_classes = set()
        self._collect_class_names(stmts)
        self._function_scopes = {}
        self._collect_function_scopes(stmts)
        self._scope_stack = []
        hoisted = [s for s in stmts if isinstance(s, (FunctionDef, ClassDef))]
        rest = [s for s in stmts if not isinstance(s, (FunctionDef, ClassDef))]
        body = self._flatten(hoisted + rest)
        module = _jit_ast.Module(body=body, type_ignores=[])
        module = _jit_ast.fix_missing_locations(module)
        self._clamp_locations(module, 1, 0)
        return module

    def visit_NullLiteral(self, n):
        return self._set_pos(_jit_ast.Constant(value=None), n)
    def visit_BoolLiteral(self, n):
        return self._set_pos(_jit_ast.Constant(value=n.value), n)
    def visit_IntLiteral(self, n):
        return self._set_pos(_jit_ast.Constant(value=n.value), n)
    def visit_FloatLiteral(self, n):
        return self._set_pos(_jit_ast.Constant(value=n.value), n)

    def visit_StringLiteral(self, n):
        if len(n.parts) == 0:
            return self._set_pos(_jit_ast.Constant(value=''), n)
        if len(n.parts) == 1 and n.parts[0].type == 'literal':
            return self._set_pos(_jit_ast.Constant(value=n.parts[0].value), n)
        vals = []
        for p in n.parts:
            if p.type == 'literal':
                vals.append(_jit_ast.Constant(value=p.value))
            else:
                vals.append(_jit_ast.FormattedValue(
                    value=_jit_ast.Call(
                        func=_jit_ast.Name(id='_jit_stringify', ctx=_jit_ast.Load()),
                        args=[self.visit(p.value)], keywords=[]),
                    conversion=-1, format_spec=None))
        return self._set_pos(_jit_ast.JoinedStr(values=vals), n)

    visit_MultilineStringLiteral = visit_StringLiteral

    def visit_Identifier(self, n):
        # Match interpreter semantics: lowercase `super` inside a method
        # resolves to super() (same as the uppercase SUPER keyword).
        if n.name.lower() == 'super':
            return self._set_pos(_jit_ast.Call(
                func=_jit_ast.Name(id='super', ctx=_jit_ast.Load()),
                args=[], keywords=[]), n)
        return self._set_pos(_jit_ast.Name(id=n.name, ctx=_jit_ast.Load()), n)

    def visit_UnaryOp(self, n):
        m = {'-': _jit_ast.USub(), 'not': _jit_ast.Not(), '+': _jit_ast.UAdd()}
        return self._set_pos(_jit_ast.UnaryOp(
            op=m.get(n.op, _jit_ast.UAdd()),
            operand=self.visit(n.operand)), n)

    def visit_BinaryOp(self, n):
        m = {'+': _jit_ast.Add(), '-': _jit_ast.Sub(), '*': _jit_ast.Mult(),
             '/': _jit_ast.Div(), '//': _jit_ast.FloorDiv(), '%': _jit_ast.Mod(),
             '**': _jit_ast.Pow(), '|': _jit_ast.BitOr(), '@': _jit_ast.MatMult()}
        if n.op == 'in':
            return self._set_pos(_jit_ast.Call(
                func=_jit_ast.Name(id='_jit_contains', ctx=_jit_ast.Load()),
                args=[self.visit(n.right), self.visit(n.left)],
                keywords=[]), n)
        if n.op in ('/', '//', '%'):
            return self._set_pos(_jit_ast.Call(
                func=_jit_ast.Name(id='_jit_div', ctx=_jit_ast.Load()),
                args=[_jit_ast.Constant(value=n.op),
                      self.visit(n.left), self.visit(n.right)],
                keywords=[]), n)
        return self._set_pos(_jit_ast.BinOp(
            left=self.visit(n.left),
            op=m.get(n.op, _jit_ast.Add()),
            right=self.visit(n.right)), n)

    def visit_ComparisonOp(self, n):
        if n.op == 'is':
            return self._set_pos(_jit_ast.Call(
                func=_jit_ast.Name(id='_jit_is', ctx=_jit_ast.Load()),
                args=[self.visit(n.left), self.visit(n.right)],
                keywords=[]), n)
        m = {'==': _jit_ast.Eq(), '!=': _jit_ast.NotEq(),
             '<': _jit_ast.Lt(), '<=': _jit_ast.LtE(),
             '>': _jit_ast.Gt(), '>=': _jit_ast.GtE()}
        return self._set_pos(_jit_ast.Compare(
            left=self.visit(n.left),
            ops=[m.get(n.op, _jit_ast.Eq())],
            comparators=[self.visit(n.right)]), n)

    def visit_LogicalAnd(self, n):
        return self._set_pos(_jit_ast.BoolOp(
            op=_jit_ast.And(),
            values=[self.visit(n.left), self.visit(n.right)]), n)

    def visit_LogicalOr(self, n):
        return self._set_pos(_jit_ast.BoolOp(
            op=_jit_ast.Or(),
            values=[self.visit(n.left), self.visit(n.right)]), n)

    def _truthy(self, expr):
        return _jit_ast.Call(
            func=_jit_ast.Name(id='_jit_truthy', ctx=_jit_ast.Load()),
            args=[expr], keywords=[])

    def visit_NotIn(self, n):
        return self._set_pos(_jit_ast.UnaryOp(
            op=_jit_ast.Not(),
            operand=_jit_ast.Call(
                func=_jit_ast.Name(id='_jit_contains', ctx=_jit_ast.Load()),
                args=[self.visit(n.right), self.visit(n.left)],
                keywords=[])), n)

    def visit_IsNot(self, n):
        return self._set_pos(_jit_ast.Call(
            func=_jit_ast.Name(id='_jit_isnot', ctx=_jit_ast.Load()),
            args=[self.visit(n.left), self.visit(n.right)],
            keywords=[]), n)

    def visit_MemberAccess(self, n):
        return self._set_pos(_jit_ast.Attribute(
            value=self.visit(n.obj), attr=n.member, ctx=_jit_ast.Load()), n)

    def visit_IndexAccess(self, n):
        if isinstance(n.index, TupleLiteral):
            s = _jit_ast.Tuple(elts=[self.visit(e) for e in n.index.elements],
                              ctx=_jit_ast.Load())
        else:
            s = self.visit(n.index)
        return self._set_pos(_jit_ast.Subscript(
            value=self.visit(n.obj), slice=s, ctx=_jit_ast.Load()), n)

    def visit_SliceAccess(self, n):
        return self._set_pos(_jit_ast.Subscript(
            value=self.visit(n.obj),
            slice=_jit_ast.Slice(
                lower=self.visit(n.start) if n.start else None,
                upper=self.visit(n.stop) if n.stop else None,
                step=self.visit(n.step) if n.step else None),
            ctx=_jit_ast.Load()), n)

    def _is_super_call(self, n):
        if isinstance(n, SuperExpr):
            return True
        return isinstance(n, FunctionCall) and isinstance(n.func, SuperExpr)

    def visit_FunctionCall(self, n):
        func = self.visit(n.func)
        if (isinstance(n.func, Identifier) and n.func.name == 'type'
                and len(n.positional_args) == 3
                and not n.star_args and not n.double_star_kwargs):
            return self._set_pos(_jit_ast.Call(
                func=_jit_ast.Name(id='_jit_real_type', ctx=_jit_ast.Load()),
                args=[self.visit(a) for a in n.positional_args],
                keywords=[_jit_ast.keyword(arg=name, value=self.visit(expr))
                          for name, expr in n.keyword_args]), n)
        if isinstance(n.func, SuperExpr):
            if (not n.positional_args and not n.keyword_args
                    and not n.star_args and not n.double_star_kwargs):
                return self._set_pos(_jit_ast.Call(
                    func=_jit_ast.Name(id='super', ctx=_jit_ast.Load()),
                    args=[], keywords=[]), n)
        args = [self.visit(a) for a in n.positional_args]
        for sa in n.star_args:
            args.append(_jit_ast.Starred(value=self.visit(sa), ctx=_jit_ast.Load()))
        keywords = [_jit_ast.keyword(arg=name, value=self.visit(expr))
                    for name, expr in n.keyword_args]
        for dskw in n.double_star_kwargs:
            keywords.append(_jit_ast.keyword(arg=None, value=self.visit(dskw)))
        return self._set_pos(_jit_ast.Call(func=func, args=args,
                                           keywords=keywords), n)

    def visit_LambdaExpr(self, n):
        a = self._make_arguments(n.params, n.param_defaults, None, None)
        return self._set_pos(_jit_ast.Lambda(
            args=a, body=self.visit(n.body)), n)

    def visit_ListLiteral(self, n):
        return self._set_pos(_jit_ast.List(
            elts=[self.visit(e) for e in n.elements],
            ctx=_jit_ast.Load()), n)

    def visit_DictLiteral(self, n):
        keys = [self.visit(k) for k, v in n.entries]
        vals = [self.visit(v) for k, v in n.entries]
        return self._set_pos(_jit_ast.Dict(keys=keys, values=vals), n)

    def visit_TupleLiteral(self, n):
        return self._set_pos(_jit_ast.Tuple(
            elts=[self.visit(e) for e in n.elements],
            ctx=_jit_ast.Load()), n)

    def visit_ListComprehension(self, n):
        gens = [self._make_comprehension(l) for l in n.loops]
        return self._set_pos(_jit_ast.ListComp(
            elt=self.visit(n.element_expr), generators=gens), n)

    def visit_DictComprehension(self, n):
        gens = [self._make_comprehension(l) for l in n.loops]
        return self._set_pos(_jit_ast.DictComp(
            key=self.visit(n.key_expr),
            value=self.visit(n.value_expr),
            generators=gens), n)

    def visit_SuperExpr(self, n):
        return self._set_pos(_jit_ast.Call(
            func=_jit_ast.Name(id='super', ctx=_jit_ast.Load()),
            args=[], keywords=[]), n)

    def _make_target(self, t):
        if isinstance(t, Identifier):
            return _jit_ast.Name(id=t.name, ctx=_jit_ast.Store())
        elif isinstance(t, MemberAccess):
            return _jit_ast.Attribute(
                value=self.visit(t.obj), attr=t.member,
                ctx=_jit_ast.Store())
        elif isinstance(t, IndexAccess):
            if isinstance(t.index, TupleLiteral):
                s = _jit_ast.Tuple(elts=[self.visit(e) for e in t.index.elements],
                                   ctx=_jit_ast.Load())
            else:
                s = self.visit(t.index)
            return _jit_ast.Subscript(
                value=self.visit(t.obj), slice=s, ctx=_jit_ast.Store())
        elif isinstance(t, SliceAccess):
            return _jit_ast.Subscript(
                value=self.visit(t.obj),
                slice=_jit_ast.Slice(
                    lower=self.visit(t.start) if t.start else None,
                    upper=self.visit(t.stop) if t.stop else None,
                    step=self.visit(t.step) if t.step else None),
                ctx=_jit_ast.Store())
        return _jit_ast.Name(id='unknown', ctx=_jit_ast.Store())

    def visit_Assignment(self, n):
        if len(n.targets) > 1:
            targets = [self._make_target(t) for t in n.targets]
            tt = _jit_ast.Tuple(elts=targets, ctx=_jit_ast.Store())
            if len(n.values) == 1:
                v = self.visit(n.values[0])
            else:
                v = _jit_ast.Tuple(elts=[self.visit(x) for x in n.values],
                                   ctx=_jit_ast.Load())
            return self._set_pos(_jit_ast.Assign(targets=[tt], value=v), n)
        target = self._make_target(n.targets[0])
        if len(n.values) == 1:
            v = self.visit(n.values[0])
            if isinstance(n.values[0], TupleLiteral):
                v = _jit_ast.List(elts=v.elts, ctx=_jit_ast.Load())
        else:
            v = _jit_ast.List(elts=[self.visit(x) for x in n.values],
                              ctx=_jit_ast.Load())
        return self._set_pos(_jit_ast.Assign(targets=[target], value=v), n)

    def visit_CompoundAssignment(self, n):
        m = {'+': _jit_ast.Add(), '-': _jit_ast.Sub(), '*': _jit_ast.Mult(),
             '/': _jit_ast.Div(), '//': _jit_ast.FloorDiv(),
             '%': _jit_ast.Mod()}
        return self._set_pos(_jit_ast.AugAssign(
            target=self._make_target(n.target),
            op=m.get(n.op, _jit_ast.Add()),
            value=self.visit(n.value)), n)

    def visit_ExprStatement(self, n):
        return self._set_pos(_jit_ast.Expr(value=self.visit(n.expr)), n)

    def visit_IfStatement(self, n):
        test = self._truthy(self.visit(n.condition))
        body = self._body(n.then_body, n)
        orelse = self._body(n.else_body, n) if n.else_body else []
        for cond, stmts in reversed(n.elseif_clauses):
            orelse = [self._set_pos(_jit_ast.If(
                test=self._truthy(self.visit(cond)),
                body=self._body(stmts, n), orelse=orelse), n)]
        return self._set_pos(_jit_ast.If(test=test, body=body, orelse=orelse), n)

    def visit_WhileStatement(self, n):
        return self._set_pos(_jit_ast.While(
            test=self._truthy(self.visit(n.condition)),
            body=self._body(n.body, n), orelse=[]), n)

    def visit_ForCollectionStatement(self, n):
        if len(n.var_names) == 1:
            target = _jit_ast.Name(id=n.var_names[0], ctx=_jit_ast.Store())
            iter_expr = self.visit(n.iterable)
        else:
            target = _jit_ast.Tuple(
                elts=[_jit_ast.Name(id=v, ctx=_jit_ast.Store())
                      for v in n.var_names], ctx=_jit_ast.Store())
            iter_expr = _jit_ast.Call(
                func=_jit_ast.Name(id='_jit_iter_pairs', ctx=_jit_ast.Load()),
                args=[self.visit(n.iterable)], keywords=[])
        iter_call = _jit_ast.Call(
            func=_jit_ast.Name(id='_jit_iter', ctx=_jit_ast.Load()),
            args=[iter_expr], keywords=[])
        return self._set_pos(_jit_ast.For(
            target=target, iter=iter_call,
            body=self._body(n.body, n), orelse=[]), n)

    def visit_ForNumericStatement(self, n):
        args = [self.visit(n.start), self.visit(n.end)]
        if n.step:
            args.append(self.visit(n.step))
        iter_call = _jit_ast.Call(
            func=_jit_ast.Name(id='_jit_numeric_range', ctx=_jit_ast.Load()),
            args=args, keywords=[])
        return self._set_pos(_jit_ast.For(
            target=_jit_ast.Name(id=n.var_name, ctx=_jit_ast.Store()),
            iter=iter_call,
            body=self._body(n.body, n), orelse=[]), n)

    def visit_BreakStatement(self, n):
        return self._set_pos(_jit_ast.Break(), n)

    def visit_ContinueStatement(self, n):
        return self._set_pos(_jit_ast.Continue(), n)

    def visit_ReturnStatement(self, n):
        if len(self._scope_stack) == 0:
            exit_args = [self.visit(n.value)] if n.value else []
            return self._set_pos(_jit_ast.Expr(value=_jit_ast.Call(
                func=_jit_ast.Attribute(
                    value=_jit_ast.Name(id='sys', ctx=_jit_ast.Load()),
                    attr='exit', ctx=_jit_ast.Load()),
                args=exit_args, keywords=[])), n)
        return self._set_pos(_jit_ast.Return(
            value=self.visit(n.value) if n.value else None), n)

    def _make_arguments(self, params, defaults, star, dstar, prepend_self=False):
        all_p = (['self'] + list(params)) if (prepend_self and (not params or params[0] != 'self')) else list(params)
        args = [_jit_ast.arg(arg=p, annotation=None) for p in all_p]
        dlist = []
        for p in all_p:
            if p in defaults:
                dlist.append(self.visit(defaults[p]))
        return _jit_ast.arguments(
            posonlyargs=[], args=args,
            vararg=_jit_ast.arg(arg=star, annotation=None) if star else None,
            kwonlyargs=[], kw_defaults=[],
            kwarg=_jit_ast.arg(arg=dstar, annotation=None) if dstar else None,
            defaults=dlist)

    def visit_FunctionDef(self, n, prepend_self=False):
        info = self._function_scopes.get(
            id(n), {'params': set(), 'loop_vars': set(), 'assigned': set()})
        local_names = set(info['params']) | set(info['loop_vars'])
        decls = []
        reads = info.get('reads', set())
        for var in sorted(info['assigned'] - local_names):
            # PyBASIC interpreter semantics: a write-only assignment is
            # LOCAL; only a name that is also READ in the same body
            # promotes to the enclosing binding. Match that by gating
            # global/nonlocal on `var in reads`.
            if var not in reads:
                continue
            if var in self.module_globals:
                decls.append(self._synthetic_pos(
                    _jit_ast.Global(names=[var]), n))
            else:
                for enc in reversed(self._scope_stack):
                    if (var in enc['params'] or var in enc['loop_vars']
                            or var in enc['assigned']):
                        decls.append(self._synthetic_pos(
                            _jit_ast.Nonlocal(names=[var]), n))
                        break
        args = self._make_arguments(n.params, n.param_defaults,
                                    n.star_param, n.double_star_param,
                                    prepend_self=prepend_self)
        body = decls[:]
        # *args arrives as tuple from Python; matches interpreter.
        self._scope_stack.append(info)
        try:
            body.extend(self._flatten(n.body))
        finally:
            self._scope_stack.pop()
        if not body:
            body = [self._synthetic_pos(_jit_ast.Pass(), n)]
        # Match interpreter: ASYNC SUB runs synchronously on call.
        return self._set_pos(_jit_ast.FunctionDef(
            name=n.name, args=args, body=body,
            decorator_list=[], returns=None), n)

    def visit_ClassDef(self, n):
        bases = [self.visit(p) for p in (n.parents or [])]
        methods = []
        saved = self._scope_stack
        self._scope_stack = []
        try:
            for m in n.methods:
                pm = self.visit_FunctionDef(m, prepend_self=True)
                if pm.name == 'new':
                    pm.name = '__init__'
                methods.append(pm)
        finally:
            self._scope_stack = saved
        body = []
        for cname, cexpr in (n.class_assignments or []):
            if cname == '__body__':
                sub = self.visit(cexpr)
                if isinstance(sub, list):
                    body.extend(sub)
                elif sub is not None:
                    body.append(sub)
            else:
                v = self.visit(cexpr)
                body.append(self._synthetic_pos(_jit_ast.Assign(
                    targets=[_jit_ast.Name(id=cname, ctx=_jit_ast.Store())],
                    value=v), n))
        body.extend(methods)
        if not body:
            body = [self._synthetic_pos(_jit_ast.Pass(), n)]
        return self._set_pos(_jit_ast.ClassDef(
            name=n.name, bases=bases, keywords=[],
            body=body, decorator_list=[]), n)

    def visit_SwitchStatement(self, n):
        tmp = '__jit_switch_val__'
        assign = self._synthetic_pos(_jit_ast.Assign(
            targets=[_jit_ast.Name(id=tmp, ctx=_jit_ast.Store())],
            value=self.visit(n.expr)), n)
        orelse = self._body(n.default_body, n) if n.default_body else []
        for cv, body in reversed(n.cases):
            test = self._case_test(tmp, cv)
            orelse = [self._synthetic_pos(_jit_ast.If(
                test=test, body=self._body(body, n), orelse=orelse), n)]
        delete = self._synthetic_pos(_jit_ast.Delete(
            targets=[_jit_ast.Name(id=tmp, ctx=_jit_ast.Del())]), n)
        return [assign] + orelse + [delete]

    def _case_test(self, tmp, cv):
        val = _jit_ast.Name(id=tmp, ctx=_jit_ast.Load())
        if isinstance(cv, CaseRange):
            return _jit_ast.Compare(
                left=self.visit(cv.start),
                ops=[_jit_ast.LtE(), _jit_ast.LtE()],
                comparators=[val, self.visit(cv.end)])
        if isinstance(cv, CaseValueList):
            return _jit_ast.Compare(
                left=val, ops=[_jit_ast.In()],
                comparators=[_jit_ast.List(
                    elts=[self.visit(v) for v in cv.values],
                    ctx=_jit_ast.Load())])
        return _jit_ast.Compare(
            left=val, ops=[_jit_ast.Eq()],
            comparators=[self.visit(cv)])

    def visit_TryStatement(self, n):
        handlers = []
        for exc_type, var_name, body in n.catch_clauses:
            b = self._body(body, n)
            if var_name:
                b = [self._synthetic_pos(_jit_ast.Assign(
                    targets=[_jit_ast.Name(id=var_name, ctx=_jit_ast.Store())],
                    value=_jit_ast.Call(
                        func=_jit_ast.Name(id='_jit_exc_message',
                                           ctx=_jit_ast.Load()),
                        args=[_jit_ast.Name(id=var_name, ctx=_jit_ast.Load())],
                        keywords=[])), n)] + b
            exc_expr = _jit_ast.Call(
                func=_jit_ast.Name(id='_jit_resolve_exception', ctx=_jit_ast.Load()),
                args=[_jit_ast.Constant(value=exc_type)], keywords=[])
            handlers.append(_jit_ast.ExceptHandler(
                type=exc_expr, name=var_name, body=b))
        finalbody = self._body(n.finally_body, n) if n.finally_body else []
        if not handlers and not finalbody:
            return self._body(n.try_body, n)
        return self._set_pos(_jit_ast.Try(
            body=self._body(n.try_body, n),
            handlers=handlers, orelse=[], finalbody=finalbody), n)

    def visit_RaiseStatement(self, n):
        if n.exception_expr is None:
            return self._set_pos(_jit_ast.Raise(exc=None, cause=None), n)
        e = n.exception_expr
        if isinstance(e, FunctionCall) and isinstance(e.func, Identifier):
            exc_name = e.func.name
            args = [self.visit(a) for a in e.positional_args]
            kw = [_jit_ast.keyword(arg=k, value=self.visit(v))
                  for k, v in e.keyword_args]
            call = _jit_ast.Call(
                func=_jit_ast.Name(id='_jit_make_exception', ctx=_jit_ast.Load()),
                args=[_jit_ast.Constant(value=exc_name)] + args,
                keywords=kw)
            return self._set_pos(_jit_ast.Raise(exc=call, cause=None), n)
        return self._set_pos(_jit_ast.Raise(
            exc=self.visit(e), cause=None), n)

    def visit_ImportStatement(self, n):
        parts = n.module_path.split('.')
        if n.alias:
            return self._set_pos(_jit_ast.Import(names=[
                _jit_ast.alias(name=n.module_path, asname=n.alias)]), n)
        if len(parts) > 1:
            root = parts[0]
            return self._set_pos(_jit_ast.Assign(
                targets=[_jit_ast.Name(id=root, ctx=_jit_ast.Store())],
                value=_jit_ast.Call(
                    func=_jit_ast.Name(id='_jit_import_proxy', ctx=_jit_ast.Load()),
                    args=[_jit_ast.Constant(value=root),
                          _jit_ast.Constant(value=n.module_path)],
                    keywords=[])), n)
        return self._set_pos(_jit_ast.Import(names=[
            _jit_ast.alias(name=n.module_path, asname=n.alias)]), n)

    def visit_FromImportStatement(self, n):
        names = [_jit_ast.alias(name=nm, asname=al) for nm, al in n.names]
        return self._set_pos(_jit_ast.ImportFrom(
            module=n.module_path, names=names, level=0), n)

    def visit_AssertStatement(self, n):
        return self._set_pos(_jit_ast.Assert(
            test=self.visit(n.expr),
            msg=self.visit(n.msg) if n.msg is not None else None), n)

    def visit_PassStatement(self, n):
        return self._set_pos(_jit_ast.Pass(), n)

    def visit_AwaitExpr(self, n):
        return self._set_pos(_jit_ast.Call(
            func=_jit_ast.Name(id='_jit_await', ctx=_jit_ast.Load()),
            args=[self.visit(n.expr)], keywords=[]), n)

    def _make_comprehension(self, loop):
        var_name, iterable_expr, filter_expr = loop
        target = _jit_ast.Name(id=var_name, ctx=_jit_ast.Store())
        iter_val = self.visit(iterable_expr)
        ifs = [self._truthy(self.visit(filter_expr))] if filter_expr else []
        return _jit_ast.comprehension(target=target, iter=iter_val,
                                      ifs=ifs, is_async=0)


_JIT_SHIM = r"""
# ---------- JIT runtime shim ----------
import builtins as _jit_builtins
_jit_real_type = _jit_builtins.type

def _jit_stringify(v):
    return "null" if v is None else str(v)

def _jit_truthy(v):
    if v is None or v is False: return False
    if v is True: return True
    t = type(v)
    if t is int or t is float: return v != 0
    if t is str or t is list or t is tuple or t is dict: return len(v) > 0
    try:
        return bool(v)
    except (TypeError, ValueError) as e:
        raise TypeError("truth value of " + t.__name__ + " is ambiguous: " + str(e))

def _jit_is(a, b): return a is b
def _jit_isnot(a, b): return a is not b

def _jit_contains(container, item):
    try: return item in container
    except TypeError: return False

def _jit_iter(obj):
    if hasattr(obj, '__iter__'):
        r = obj.__iter__()
        if hasattr(r, '__next__'): return r
        return iter(r)
    return iter(obj)

def _jit_iter_pairs(obj):
    if isinstance(obj, dict): return obj.items()
    return obj

def _jit_div(op, left, right):
    if right == 0:
        if op == '/': raise ZeroDivisionError("division by zero")
        elif op == '//': raise ZeroDivisionError_("floor division by zero")
        else: raise ZeroDivisionError_("modulo by zero")
    if op == '/': return left / right
    elif op == '//': return left // right
    else: return left % right

def _jit_numeric_range(start, end, step=1):
    if step > 0: return range(start, end + 1, step)
    elif step < 0: return range(start, end - 1, step)
    raise ValueError('step cannot be zero')

def _jit_resolve_exception(name):
    if name in EXCEPTION_TYPES:
        cls = EXCEPTION_TYPES[name]
        for base in cls.__bases__:
            if base is not PyLuaException and base is not Exception:
                return base
        return cls
    return Exception

def _jit_exc_message(exc):
    m = getattr(exc, 'message', None)
    return m if m is not None else str(exc)

def _jit_make_exception(name, *args, **kwargs):
    if name in EXCEPTION_TYPES:
        cls = EXCEPTION_TYPES[name]
        try:
            return cls(*args, **kwargs)
        except TypeError:
            for base in cls.__bases__:
                if base is not PyLuaException and base is not Exception:
                    return base(*args, **kwargs)
            raise
    py_cls = getattr(_jit_builtins, name, Exception)
    return py_cls(*args, **kwargs)

def _jit_await(value):
    # Match interpreter AWAIT: string task ids block on the background task;
    # coroutines are driven; everything else passes through.
    import asyncio as _a
    if isinstance(value, str):
        with _TASKS_LOCK:
            known = value in _TASKS
        if known:
            return _bi_await(value)
    if _a.iscoroutine(value):
        return _a.run(value)
    return value

def _jit_import_proxy(root, full):
    import importlib as _il
    class _Proxy:
        def __init__(self, prefix, r):
            self._prefix = prefix; self._root = r; self._children = {}
        def __getattr__(self, nm):
            if nm in self._children: return self._children[nm]
            try:
                m = _il.import_module(self._prefix + "." + nm)
                self._children[nm] = m; return m
            except ImportError: pass
            try:
                rm = _il.import_module(self._root)
                v = getattr(rm, nm); self._children[nm] = v; return v
            except (ImportError, AttributeError):
                raise AttributeError(f"module '{self._prefix}' has no attribute '{nm}'")
    return _Proxy(root, root)

# list-returning versions to match interpreter builtins
def map(fn, *iterables):
    return list(_jit_builtins.map(fn, *iterables))
def filter(fn, iterable):
    return list(_jit_builtins.filter(fn, iterable))
def reversed(seq):
    return list(_jit_builtins.reversed(seq))

# Uppercase builtin aliases
PRINT = _jit_builtins.print
LEN = _jit_builtins.len
TYPE = _jit_builtins.type
ISINSTANCE = _jit_builtins.isinstance
ISSUBCLASS = _jit_builtins.issubclass
RANGE = _jit_builtins.range
INT = _jit_builtins.int
FLOAT = _jit_builtins.float
STR = _jit_builtins.str
BOOL = _jit_builtins.bool
LIST = _jit_builtins.list
TUPLE = _jit_builtins.tuple
DICT = _jit_builtins.dict
SET = _jit_builtins.set
SUM = _jit_builtins.sum
ABS = _jit_builtins.abs
MIN = _jit_builtins.min
MAX = _jit_builtins.max
SORTED = _jit_builtins.sorted
REVERSED = _jit_builtins.reversed
ENUMERATE = _jit_builtins.enumerate
ZIP = _jit_builtins.zip
MAP = _jit_builtins.map
FILTER = _jit_builtins.filter
ROUND = _jit_builtins.round
ORD = _jit_builtins.ord
CHR = _jit_builtins.chr
HEX = _jit_builtins.hex
BIN = _jit_builtins.bin
REPR = _jit_builtins.repr
OPEN = _jit_builtins.open
INPUT = _jit_builtins.input
ANY = _jit_builtins.any
ALL = _jit_builtins.all
CALLABLE = _jit_builtins.callable
GETATTR = _jit_builtins.getattr
SETATTR = _jit_builtins.setattr
HASATTR = _jit_builtins.hasattr
ID = _jit_builtins.id
HASH = _jit_builtins.hash
FORMAT = _jit_builtins.format
NULL = None
TRUE = True
FALSE = False
EXCEPTION = Exception
SUPER = super
OBJECT = object
VALUEERROR = ValueError
TYPEERROR = TypeError
INDEXERROR = IndexError
KEYERROR = KeyError
NAMEERROR = NameError
ZERODIVISIONERROR = ZeroDivisionError
RUNTIMEERROR = RuntimeError
IMPORTERROR = ImportError
ATTRIBUTEERROR = AttributeError
ASSERTIONERROR = AssertionError
NOTIMPLEMENTEDERROR = NotImplementedError
OVERFLOWERROR = OverflowError
OSERROR = OSError
FILENOTFOUNDERROR = FileNotFoundError
STOPITERATION = StopIteration
PYBASICEXCEPTION = PyLuaException
"""


def jit_run(source, filename):
    """Transpile PyBASIC source to Python, compile, exec."""
    import ast as _ast
    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()
    parser = Parser(tokens, filename, source)
    stmts = parser.parse()

    compiler = PyBasicToPythonCompiler()
    py_ast = compiler.compile_module(stmts)
    py_src = _ast.unparse(py_ast)

    full_src = _JIT_SHIM + "\n" + py_src

    ns = {
        '__name__': '__main__',
        '__file__': filename,
        'PyLuaException': PyLuaException,
        'ValueError_': ValueError_,
        'TypeError_': TypeError_,
        'IndexError_': IndexError_,
        'KeyError_': KeyError_,
        'NameError_': NameError_,
        'ZeroDivisionError_': ZeroDivisionError_,
        'RuntimeError_': RuntimeError_,
        'ImportError_': ImportError_,
        'AttributeError_': AttributeError_,
        'StopIteration_': StopIteration_,
        'FileNotFoundError_': FileNotFoundError_,
        'OSError_': OSError_,
        'NotImplementedError_': NotImplementedError_,
        'OverflowError_': OverflowError_,
        'AssertionError_': AssertionError_,
        'EXCEPTION_TYPES': EXCEPTION_TYPES,
    }
    ns.update(EXTENDED_BUILTINS)
    ns.update({name.upper(): fn for name, fn in EXTENDED_BUILTINS.items()})

    def _jit_task_run(task_id, target, *task_args):
        fn = ns.get(str(target))
        if fn is None or not callable(fn):
            raise RuntimeError_(f"TASK_RUN: unknown SUB/FUNCTION '{target}'")
        return _start_task(None, task_id, fn, list(task_args))

    ns['task_run'] = _jit_task_run
    ns['TASK_RUN'] = _jit_task_run
    ns['_TASKS'] = _TASKS
    ns['_TASKS_LOCK'] = _TASKS_LOCK
    ns['_bi_await'] = _bi_await

    code = compile(full_src, filename, 'exec')
    exec(code, ns)
    return ns

# ==================== END JIT COMPILER ====================


if __name__ == '__main__':
    main()