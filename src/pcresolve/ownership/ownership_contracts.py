## @package pcresolve.ownership.ownership_contracts
#  Define evidence-backed ownership contracts.
#
#
#  Evidence-backed ownership and Python-shape result contracts.
#
#  These rules are ownership policy, not shared program facts. Both the
#  single-file and project analyzers import them without depending on each
#  other's implementation.
#  根据已记录证据提供归属和 Python 结果形态契约，供两种归属分析器使用。



from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import MappingProxyType

from pcresolve.ownership.sources import PythonShape, TupleSource, UnknownSource


## Validate a dotted callable identity without accepting partial or wildcard names.
## 校验完整的可调用对象路径，拒绝部分名称和通配符。
#
#  @param path Fully qualified import path.
#  @return None.
def _validate_path(path):
    if (not isinstance(path, str) or "." not in path
            or not all(part.isidentifier() for part in path.split("."))):
        raise ValueError("Expected a qualified import path")


## Positional evidence for tuple elements produced by an imported callable.
## 导入调用返回的元组中，各位置与生产调用同属一个库的证据。
@dataclass(frozen=True)
class TupleLayout:
    path: str
    size: int
    same_owner: tuple
    default_only: tuple = ()

    ## Freeze and validate distinct positions within a fixed tuple.
    ## 固化并验证定长元组中不重复的元素位置。
    #
    #  @return None.
    def __post_init__(self):
        _validate_path(self.path)
        if type(self.size) is not int or self.size <= 0:
            raise ValueError("Expected a positive tuple size")
        object.__setattr__(self, "same_owner", tuple(self.same_owner))
        object.__setattr__(self, "default_only", tuple(self.default_only))
        positions = self.same_owner + self.default_only
        if (any(type(i) is not int or not 0 <= i < self.size for i in positions)
                or len(set(positions)) != len(positions)):
            raise ValueError("Expected distinct in-range tuple positions")


## A selector returning the declared object registered under a known string key.
## 按已知字符串键返回对应声明对象的选择方法契约。
@dataclass(frozen=True)
class MemberLookup:
    selector: str
    constructor: str
    parameter: str
    rename_keyword: str = ""
    max_positional: int = 0

    ## Require exact import paths and a bounded constructor signature.
    ## 校验完整导入路径和构造器位置参数上限。
    #
    #  @return None.
    def __post_init__(self):
        for path in (self.selector, self.constructor):
            _validate_path(path)
        for name in (self.parameter, self.rename_keyword):
            if not isinstance(name, str) or (name and not name.isidentifier()):
                raise ValueError("Expected a keyword name or an empty string")
        if type(self.max_positional) is not int or self.max_positional < 0:
            raise ValueError("Expected a nonnegative positional argument limit")


_LOOKUPS = ContextVar("pcresolve_member_lookups", default=MappingProxyType({}))
_LAYOUTS = ContextVar("pcresolve_tuple_layouts", default=MappingProxyType({}))


## Obtain the fixed contract snapshot for a new project analyzer.
## 为新建的项目分析器获取固定的契约快照。
#
#  @return Read-only mapping of selector and constructor paths to contracts.
def current_member_lookups():
    return _LOOKUPS.get()


## Scope a validated immutable contract table to new analyzers.
## 在当前上下文为新分析器设置经过校验的不可变契约表。
#
#  @param variable Context variable for this contract family.
#  @param contracts User-supplied evidence.
#  @param expected Accepted contract type.
#  @param identity Function selecting the exact lookup key.
#  @return Context manager restoring the previous contracts on exit.
@contextmanager
def _scoped_contracts(variable, contracts, expected, identity):
    result = {}
    for contract in contracts:
        if not isinstance(contract, expected):
            raise TypeError("Expected a " + expected.__name__ + " contract")
        key = identity(contract)
        if key in result:
            raise ValueError("Duplicate contract for " + str(key))
        result[key] = contract
    token = variable.set(MappingProxyType(result))
    try:
        yield
    finally:
        variable.reset(token)


## Scope selector contracts to new analyzers.
## 为当前上下文中新建的分析器设置成员查询契约。
#
#  @param lookups Iterable of MemberLookup contracts.
#  @return Context manager restoring the previous contracts on exit.
def member_lookups(lookups):
    return _scoped_contracts(_LOOKUPS, lookups, MemberLookup,
                             lambda item: (item.selector, item.constructor))


## Scope exact tuple layouts to new analyzers.
## 为当前上下文中新建的分析器设置精确的元组布局。
#
#  @param layouts Iterable of TupleLayout contracts.
#  @return Context manager restoring the previous layouts on exit.
def tuple_layouts(layouts):
    return _scoped_contracts(_LAYOUTS, layouts, TupleLayout, lambda item: item.path)


## Snapshot the tuple layouts for a new analyzer.
## 获取新分析器使用的元组布局快照。
#
#  @return Immutable mapping of callable paths to layouts.
def current_tuple_layouts():
    return _LAYOUTS.get()


# 1.0.5 P1: known conversion targets.  Method calls (to_numpy())
# change the result type; bare attribute reads (values) also
# change the result type.  Bare method references (df.to_numpy
# without calling) are NOT conversions.
_CONVERSION_METHOD_TARGETS = {
    ("pandas", "to_numpy"): "numpy",
}
_CONVERSION_ATTRIBUTE_TARGETS = {
    ("pandas", "values"): "numpy",
}

# Verified attribute-result contracts.  The receiver owner must already be
# import-backed; matching an attribute name alone is never sufficient.
_ATTRIBUTE_RESULT_OWNER_CONTRACTS = {
    ("bs4", "text"): (
        "python", "public-api:bs4.PageElement.text", PythonShape("str")),
    ("requests", "text"): (
        "python", "public-api:requests.Response.text", PythonShape("str")),
    ("spacy", "text"): (
        "python", "public-api:spacy Token/Span/Doc.text",
        PythonShape("str")),
    ("xml", "text"): (
        "python", "python-stdlib:xml.etree.ElementTree.Element.text",
        PythonShape("str")),
}

# Verified result-object contracts for import-backed calls.  The callable keeps
# its own library owner; each contract applies only to the object returned
# across an assignment or chained-call boundary.  Values contain
# (result_owner, evidence).  Evidence points to a checked Python/stdlib
# contract, a public API contract, or a committed runtime probe.
_FUNCTION_RESULTS = {
    "scipy.spatial.distance.cdist": (
        "numpy", "probe:receiver_ownership"),
    "scipy.linalg.svd": (
        "python", "probe:machine_learning_svd"),
    "scipy.interpolate.bisplev": (
        "numpy", "public-api:scipy.interpolate.bisplev"),
    "seaborn.barplot": (
        "matplotlib", "public-api:seaborn.barplot"),
    "seaborn.stripplot": (
        "matplotlib", "public-api:seaborn.stripplot"),
    "seaborn.swarmplot": (
        "matplotlib", "public-api:seaborn.swarmplot"),
    "matplotlib.pyplot.figure": (
        "matplotlib", "public-api:matplotlib.pyplot.figure"),
    "matplotlib.pyplot.gca": (
        "matplotlib", "public-api:matplotlib.pyplot.gca"),
    "matplotlib.pyplot.gcf": (
        "matplotlib", "public-api:matplotlib.pyplot.gcf"),
    "matplotlib.pyplot.subplot": (
        "matplotlib", "public-api:matplotlib.pyplot.subplot"),
    "skimage.transform.downscale_local_mean": (
        "numpy", "probe:ground_truth/probes/round6_probe.py"),
    "torchvision.transforms.functional.to_tensor": (
        "torch", "public-api:torchvision.transforms.functional.to_tensor"),
    "json.dumps": (
        "python", "python-stdlib:json.dumps", PythonShape("str")),
    "json.load": (
        "python", "python-stdlib:json.load"),
    "json.loads": (
        "python", "python-stdlib:json.loads"),
    "re.compile": (
        "re", "python-stdlib:re.compile"),
}

# A module function must never match a receiver just because their names coincide.
_METHOD_RESULTS = {
    ("Box2D", "CreateDynamicBody"): (
        "Box2D", "probe:parameter_receiver_ownership"),
    ("Box2D", "CreateStaticBody"): (
        "Box2D", "probe:parameter_receiver_ownership"),
    ("numpy", "dot"): (
        "numpy", "probe:receiver_ownership"),
    ("numpy", "reshape"): (
        "numpy", "public-api:numpy.reshape"),
    ("matplotlib", "add_subplot"): (
        "matplotlib", "public-api:matplotlib.figure.Figure.add_subplot"),
    ("re", "sub"): (
        "python", "python-stdlib:re.sub", PythonShape("str")),
    ("re", "split"): (
        "python", "python-stdlib:re.split", PythonShape("list", "str")),
    ("re", "group"): (
        "python", "python-stdlib:re.Match.group", PythonShape("str")),
    ("re", "match"): (
        "re", "python-stdlib:re.match"),
    ("re", "search"): (
        "re", "python-stdlib:re.search"),
    ("re", "fullmatch"): (
        "re", "python-stdlib:re.fullmatch"),
}
# APIs exposed both as module functions and as operations on library objects.
for _path in ("numpy.dot", "numpy.reshape", "re.sub", "re.split", "re.match",
              "re.search", "re.fullmatch"):
    _FUNCTION_RESULTS[_path] = _METHOD_RESULTS[tuple(_path.split("."))]

_VERIFIED_RESULT_OWNERS = frozenset(
    contract[0] for table in (_FUNCTION_RESULTS, _METHOD_RESULTS) for contract in table.values()
)

# Owners of elements yielded by selected import-backed iterator calls. This is
# deliberately separate from aggregate results: the iterator object and
# each yielded object do not necessarily have the same ownership semantics.
_ITERATOR_ELEMENT_OWNER_MAP = {
    ("re", "finditer"): "re",
    ("glob", "glob"): ("python", PythonShape("str")),
    ("glob", "iglob"): ("python", PythonShape("str")),
    ("os", "listdir"): ("python", PythonShape("str")),
}

# Owners of items selected from selected call results.  Keep this separate
# from aggregate results because the aggregate result may be a Python
# tuple while its destructured or indexed items are import-backed objects.
_FUNCTION_ITEMS = {"scipy.linalg.svd": "numpy", "re.split": "python"}
_METHOD_ITEMS = {
    ("GPy", "predict"): "numpy",
    ("re", "split"): "python",
}
_FUNCTION_PATHS = frozenset(_FUNCTION_RESULTS) | frozenset(_FUNCTION_ITEMS)
_FUNCTION_NAMES = frozenset(path.rpartition(".")[2] for path in _FUNCTION_PATHS)

# Verified predicates that narrow a receiver owner in their true branch.
# The evidence is part of the contract so these rules remain distinguishable
# from method-name guessing.
_TYPE_GUARD_OWNER_CONTRACTS = {
    ("scipy", "issparse"): (
        "scipy", "public-api:scipy.sparse.issparse"),
}

# Verified callback-parameter contracts.  Each key is
# (library, callable, callback argument index, callback parameter index).
_CALLBACK_PARAMETER_OWNER_CONTRACTS = {
    ("re", "sub", 1, 0): (
        "re", "python-stdlib:re.sub replacement callback"),
    ("re", "subn", 1, 0): (
        "re", "python-stdlib:re.subn replacement callback"),
}

# Item kind produced by indexing selected builtin-method results.  Keep this
# table limited to contracts guaranteed by Python itself; arbitrary local
# methods with the same name do not enter this path unless their receiver kind
# is independently known.
_BUILTIN_METHOD_RESULT_ITEM_KINDS = {
    ("str", "split"): "str",
    ("str", "rsplit"): "str",
}

# The axes can be an array for non-default arguments.
# https://matplotlib.org/stable/api/_as_gen/matplotlib.pyplot.subplots.html
_DEFAULT_LAYOUTS = {
    layout.path: layout for layout in (
        TupleLayout("matplotlib.pyplot.subplots", size=2, same_owner=(0,), default_only=(1,)),
    )
}


## Separate exact function contracts from receiver method contracts.
## 区分完整路径的函数契约与接收者方法契约。
#
#  @param top Established receiver owner.
#  @param func_name Method name on that receiver.
#  @param path Verified import path, if available.
#  @return Result contract or None.
def _result_contract(top, func_name, path):
    if path is not None:
        return _FUNCTION_RESULTS.get(path)
    return _METHOD_RESULTS.get(((top or "").partition(".")[0], func_name))


## Match a verified owner for an import-backed call result.
## 匹配导入来源调用结果的已验证归属。
#
#  @param top Established callable owner or qualified prefix.
#  @param func_name Called function or method name.
#  @param path Verified import path for a function, absent for receiver-only evidence.
#  @return Result owner or None when no contract matches.
def _match_result_owner(top, func_name, path=None):
    contract = _result_contract(top, func_name, path)
    return contract[0] if contract else None


## Check whether any result-owner contract names a method.
## 检查是否存在针对该方法名的结果归属契约。
#
#  @param func_name Function or method name.
#  @return True if at least one contract uses the name.
def _has_result_owner_contract(func_name):
    return any(name == func_name for _, name in _METHOD_RESULTS)


## Match a verified owner for an import-backed attribute value.
## 匹配导入来源属性值的已验证归属。
#
#  @param top Established receiver owner or qualified prefix.
#  @param attribute Attribute name.
#  @return Result owner or None when no contract matches.
def _match_attribute_result_owner(top, attribute):
    if top is None:
        return None
    for (lib_prefix, name), contract in (
            _ATTRIBUTE_RESULT_OWNER_CONTRACTS.items()):
        if (name == attribute
                and (top == lib_prefix
                     or top.startswith(lib_prefix + "."))):
            return contract[0]
    return None


## Match a concrete Python shape from an attribute-result contract.
## 从属性结果契约匹配具体 Python 形态。
#
#  @param top Established receiver owner or qualified prefix.
#  @param attribute Attribute name.
#  @return PythonShape or None when no shape contract matches.
def _match_attribute_python_shape(top, attribute):
    if top is None:
        return None
    for (lib_prefix, name), contract in (
            _ATTRIBUTE_RESULT_OWNER_CONTRACTS.items()):
        if (name == attribute
                and len(contract) >= 3
                and (top == lib_prefix
                     or top.startswith(lib_prefix + "."))):
            return contract[2]
    return None


## Match a concrete Python shape from a call-result contract.
## 从调用结果契约匹配具体 Python 形态。
#
#  @param top Established callable owner or qualified prefix.
#  @param func_name Called function or method name.
#  @param path Verified import path for a function, absent for receiver-only evidence.
#  @return PythonShape or None when no shape contract matches.
def _match_result_python_shape(top, func_name, path=None):
    contract = _result_contract(top, func_name, path)
    return contract[2] if contract and len(contract) >= 3 else None


## Check whether an owner occurs in the verified result contracts.
## 检查归属是否出现在已验证的结果契约中。
#
#  @param owner Candidate result owner.
#  @return True if a result contract names that owner.
def _is_verified_result_owner(owner):
    return owner in _VERIFIED_RESULT_OWNERS


## Build ordered field sources only for a verified, fully qualified callable.
## 仅为已验证的完整导入路径建立有序的元素来源。
#
#  @param path Import path of the callable at evaluation time.
#  @param defaults Whether the call omits all arguments.
#  @param layouts Analyzer-local contracts keyed by exact import path.
#  @return TupleSource with unknowns at unsupported positions, or None.
def _result_tuple_fields(path, defaults, layouts=None):
    layout = (layouts or {}).get(path) or _DEFAULT_LAYOUTS.get(path)
    if layout is None:
        return None
    positions = layout.same_owner + (layout.default_only if defaults else ())
    return TupleSource(tuple(
        path if i in positions else UnknownSource("argument-dependent element")
        for i in range(layout.size)))


## Match the uniform owner of indexed or unpacked call-result items.
## 匹配调用结果索引或解包元素的统一归属。
#
#  @param top Established callable owner or qualified prefix.
#  @param func_name Called function or method name.
#  @param path Verified import path for a function, absent for receiver-only evidence.
#  @return Item owner or None when no contract matches.
def _match_result_item_owner(top, func_name, path=None):
    if path is not None:
        return _FUNCTION_ITEMS.get(path)
    return _METHOD_ITEMS.get(((top or "").partition(".")[0], func_name))


## Match the owner of elements from a verified iterator contract.
## 匹配已验证迭代器契约中元素的归属。
#
#  @param top Established callable owner or qualified prefix.
#  @param func_name Called function or method name.
#  @return Element owner or None when no contract matches.
def _match_iterator_element_owner(top, func_name):
    if top is None:
        return None
    for (lib_prefix, fn), contract in _ITERATOR_ELEMENT_OWNER_MAP.items():
        if (fn == func_name
                and (top == lib_prefix
                     or top.startswith(lib_prefix + "."))):
            return contract[0] if isinstance(contract, tuple) else contract
    return None


## Match the Python shape of elements from a verified iterator contract.
## 匹配已验证迭代器契约中元素的 Python 形态。
#
#  @param top Established callable owner or qualified prefix.
#  @param func_name Called function or method name.
#  @return PythonShape or None when no shape contract matches.
def _match_iterator_element_shape(top, func_name):
    if top is None:
        return None
    for (lib_prefix, fn), contract in _ITERATOR_ELEMENT_OWNER_MAP.items():
        if (fn == func_name
                and isinstance(contract, tuple)
                and (top == lib_prefix
                     or top.startswith(lib_prefix + "."))):
            return contract[1]
    return None

# 1.0.5 P1: numpy ufuncs that preserve the receiver's type when
# applied to pandas objects.  Probe-backed: np.log(pd.Series)
# returns pd.Series.
_RECEIVER_PRESERVE_UFUNCS = frozenset({
    "log", "exp", "sqrt", "abs", "divide",
})

# Methods known to be valid on compare-result objects, keyed by
# the result owner.  Only these (owner, method) pairs allow a
# compare-receiver call to be classified as that owner.
_COMPARE_RESULT_METHODS = {
    "numpy": frozenset(["any", "all"]),
}
