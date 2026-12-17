## @package pcresolve.ownership.collect.local_class_facts
#  Collect function-local inheritance facts during the ownership visit.
#  在归属访问期间收集函数局部类继承事实。

import ast
from dataclasses import dataclass, field, replace

from pcresolve.ownership.builtin_ownership import _has_builtin_shape_method, _is_builtin
from pcresolve.ownership.scope import Binding, SCOPE_CLASS, SCOPE_FUNCTION, SCOPE_MODULE


_LOOKUP_HOOKS = {"__bases__", "__getattribute__", "__getattr__"}
_CONSTRUCTION_HOOKS = {"__new__", "__init__", "__setattr__", *_LOOKUP_HOOKS}
_CONSTRUCTOR_METHODS = ("__new__", "__init__")


## A lexical import root and the paths observed when its enclosing body runs.
## 导入的词法根名称及其所在函数执行时观察到的路径。
@dataclass(eq=False)
class ImportRead:
    scope_id: int
    name: str
    root: str
    suffix: str = ""
    patches: frozenset = frozenset()
    saved_before_patch: bool = False
    observed: list = field(default_factory=list)


## The imported path and lexical binding from which it came.
## 导入路径及其来源词法绑定。
@dataclass(frozen=True)
class ImportedBase:
    path: str
    scope_id: int
    name: str
    binding_key: int
    guarded: bool = False
    parent_reads: tuple = ()
    read: ImportRead = field(default=None, compare=False)


## A class, its construction site, or the implicit receiver in a method body.
## 源码类、构造位置或方法体内的隐式接收者。
@dataclass(frozen=True)
class ClassValue:
    class_key: int
    construction: ast.AST = None
    capture: tuple = field(default=(), compare=False)


## A named attribute reached through an imported base.
## 经由导入基类取得的具名属性。
@dataclass(frozen=True)
class InheritedAttribute:
    receiver: ClassValue
    name: str
    capture: tuple = field(default=(), compare=False)
    callable_origins: tuple = field(default=(), compare=False)


## A selected method keeps its callable even if the attribute is replaced later.
## 取出的绑定方法保留当时的可调用对象，不随属性的后续替换而改变。
@dataclass(frozen=True)
class MethodReference:
    attribute: InheritedAttribute
    method: str = ""
    origins: tuple = ()
    capture: tuple = field(default=(), compare=False)
    read: object = field(default=None, compare=False)


## An extraction that must be validated when its defining closure executes.
## 在定义它的闭包执行时验证方法提取操作。
@dataclass(eq=False)
class MethodRead:
    reference: MethodReference
    observed: bool = False
    valid: bool = True


## String value carried by a lexical binding, including a deferred free read.
## 词法绑定携带的字符串值，包含延迟求值的自由变量读取。
@dataclass(frozen=True)
class SelectorKey:
    name: str
    capture: tuple = ()


## Producer of a result whose contract must hold at invocation.
## 产生返回值的调用位置，其契约须在实际调用时仍成立。
@dataclass(frozen=True)
class GuardedResult:
    position: tuple


## One deferred read of a class member, checked at each known invocation.
## 在每个可见调用位置验证的一次延迟类成员读取。
@dataclass(eq=False)
class MemberRead:
    receiver: ClassValue
    name: str
    accessor: str
    valid: bool = True


## A parent class evaluated in a deferred body and its visible member writes.
## 延迟作用域中求值的父类及其可见成员写入。
@dataclass(eq=False)
class ParentRead:
    receiver: ClassValue
    changed: set = field(default_factory=set)


## A direct class declaration and the evidence used to select it.
## 直接类成员声明及选取该成员的证据。
@dataclass(frozen=True)
class DeclaredMember:
    class_key: int
    name: str
    origin: ImportedBase
    typed: bool
    lookup_index: int = -1
    read: MemberRead = None
    capture: tuple = field(default=(), compare=False)
    declaration: ast.Call = field(default=None, compare=False)
    instance: ClassValue = None
    result_owner: str = ""
    producer: tuple = ()


## An alias of an object's member dictionary.
## 对象成员字典的别名。
@dataclass(frozen=True)
class MemberNamespace:
    owner: object


## Builtin type proven from an expression on this path.
## 在当前路径上由表达式证实的内置类型。
@dataclass(frozen=True)
class BuiltinValue:
    kind: str
    guarded_items: tuple = ()


## Mutations made by a directly invoked local closure.
## 直接调用局部闭包时发生的修改。
@dataclass(frozen=True)
class ClosureEffects:
    writes: frozenset
    rebinds: frozenset
    captures: frozenset
    reads: tuple
    scope_id: int
    positional: tuple
    defaults: tuple
    inputs: tuple = ()
    returns: tuple = ()


## Transient facts accumulated while visiting a deferred lexical body.
## 访问延迟执行的词法体时累积的临时事实。
@dataclass
class _Body:
    scope: object
    saved_writes: set
    positional: tuple
    defaults: tuple
    rebinds: set = field(default_factory=set)
    captures: set = field(default_factory=set)
    reads: list = field(default_factory=list)
    forwarded: set = field(default_factory=set)
    saved_fields: dict = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    returns: set = field(default_factory=set)

    ## Forward each distinct import observation once across repeated wrapper calls.
    ## 在重复的包装函数调用中只转发一次相同的导入读取。
    #
    #  @param read Root and patch context at the inner invocation.
    #  @return None.
    def forward_import(self, read):
        key = id(read.observed), read.scope_id, read.name, read.suffix, read.patches
        if key not in self.forwarded:
            self.forwarded.add(key)
            self.reads.append(read)


## Receiver writes, method calls and return evidence from a local method body.
## 主访问器在局部类方法体中收集的接收者写入、方法调用和返回证据。
@dataclass
class MethodEffects:
    definition: ast.AST
    descriptor: str = ""
    binding_key: int = 0
    closure: ClosureEffects = None
    calls: set = field(default_factory=set)
    selector: tuple = ()
    selector_guard: tuple = ()
    return_type: tuple = ()


## Members declared by one lexical class definition.
## 一个词法类定义声明的成员。
@dataclass
class ClassFacts:
    bases: tuple
    resolve_inherited: bool
    parent_key: int = None
    members: frozenset = frozenset()
    methods: dict = field(default_factory=dict)
    declarations: dict = field(default_factory=dict)


## Merge possible values without allowing unbounded growth.
## 合并可能的值并限制候选数量。
#
#  @param options Incoming value tuples.
#  @return Unique alternatives with None representing missing evidence.
def merge_values(*options):
    values = tuple(dict.fromkeys(value for group in options for value in (group or (None,))))
    return values if len(values) <= 8 else (None,)


## Get the expression at the root of a dotted attribute chain.
## 获取点式属性链的根表达式。
#
#  @param expression Attribute or leaf expression.
#  @return Root expression.
def _attribute_root(expression):
    while isinstance(expression, ast.Attribute):
        expression = expression.value
    return expression


## Read a statically spelled member name.
## 读取可静态确定的成员名称。
#
#  @param node Member name expression.
#  @return The member name or None.
def _literal_name(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


## Read the keys of an explicit member dictionary.
## 读取显式成员字典的键。
#
#  @param node Value replacing or updating the namespace.
#  @return Written members, including None for unknown keys or mapping unpacking.
def _namespace_keys(node):
    if isinstance(node, ast.Dict):
        return {_literal_name(key) for key in node.keys}
    return {None}


## Check whether a visible write can change a selected imported member.
## 判断可见写入是否可能改变已选的导入成员。
#
#  @param path Imported class path.
#  @param member Selected member name.
#  @param patches Imported receivers and members that may have been changed.
#  @return True when the selected member is affected.
def _may_be_patched(path, member, patches):
    return any((path == owner and name in {None, member, *_LOOKUP_HOOKS})
               or path.startswith(owner + "." + (name + "." if name else ""))
               or (name is not None and path == owner + "." + name)
               for owner, name in patches)


## Track inheritance identities and visible effects alongside ordinary bindings.
## 与普通绑定同步追踪继承身份和可见副作用。
class LocalInheritanceMixin:
    ## Identify a tracked class from its enclosing scope's live binding.
    ## 根据外围作用域的当前绑定识别受追踪的类。
    #
    #  @param scope Possible class scope.
    #  @return Class binding key, or None outside a supported class body.
    def _inheritance_class_key(self, scope):
        if (scope is None or scope.kind != SCOPE_CLASS
                or scope.parent.kind not in (SCOPE_FUNCTION, SCOPE_MODULE)):
            return None
        binding = scope.parent.bindings.get(scope.name)
        return self._binding_key(binding) if binding is not None else None

    ## Resolve decorators while the class scope still has its preceding bindings.
    ## 在类作用域保留方法定义前的绑定时解析装饰器。
    #
    #  @param node Function or method about to be bound.
    #  @return None.
    def _prepare_inheritance_method(self, node):
        key = self._inheritance_class_key(self.current_scope())
        cls = self._inheritance_classes.get(key)
        method = cls.methods.get(node.name) if cls is not None else None
        if method is None or method.definition is not node:
            return
        if isinstance(node.returns, (ast.Name, ast.Attribute)):
            method.return_type = self._inheritance_values(node.returns)
        if not node.decorator_list:
            method.descriptor = "instance"
        elif len(node.decorator_list) == 1:
            method.descriptor = self._native_inheritance_descriptor(node.decorator_list[0])

    ## Retain class members and methods that survived rebinding in the main visitor.
    ## 从主访问器的类作用域保留最终成员和未被重新绑定的方法。
    #
    #  @param cls Class facts collected during the class visit.
    #  @return None.
    def _finish_inheritance_class(self, cls):
        bindings = self.current_scope().bindings
        cls.members = frozenset(bindings)
        key = self._inheritance_class_key(self.current_scope())
        for name, binding in bindings.items():
            values = binding.inheritance_values
            if values and len(values) == 1 and isinstance(values[0], DeclaredMember):
                if values[0].name == name and values[0].class_key == key:
                    cls.declarations[name] = values[0]
        cls.methods = {
            name: method for name, method in cls.methods.items()
            if name in bindings and method.binding_key == self._binding_key(bindings[name])
        }
        if cls.parent_key is not None:
            parent = self._inheritance_classes[cls.parent_key]
            for inherited, own in ((parent.methods, cls.methods),
                                   (parent.declarations, cls.declarations)):
                own.update((k, v) for k, v in inherited.items() if k not in cls.members)
            cls.members = cls.members | parent.members

    ## Attach the implicit receiver to its real parameter binding during the main visit.
    ## 在主访问器中将隐式接收者附加到真实的形参绑定。
    #
    #  @param node Method or function definition.
    #  @return Summary to receive the method's closure, or None for other functions.
    def _enter_inheritance_method(self, node):
        scope = self.current_scope().parent
        key = self._inheritance_class_key(scope)
        cls = self._inheritance_classes.get(key)
        method = cls.methods.get(node.name) if cls is not None else None
        if method is None or method.definition is not node or not method.descriptor:
            return None
        method.binding_key = self._binding_key(scope.bindings[node.name])
        args = node.args.posonlyargs + node.args.args
        if args and method.descriptor != "staticmethod":
            parameter = args[0]
            # Let the ordinary closure machinery substitute the invoked receiver.
            # 交给现有闭包逻辑，在调用时换入实际接收者。
            instance = node if method.descriptor == "instance" else None
            body = self.current_scope()
            capture = (id(body), parameter.arg, instance)
            values = (ClassValue(key, instance, capture),)
            if parameter.arg in body.bindings:
                self._set_inheritance_values(parameter.arg, values)
            else:
                body.implicit_receiver = Binding(
                    parameter.arg, "local", body.kind, parameter.lineno, parameter.col_offset,
                    binding_kind="parameter", inheritance_values=values)
            method.selector = self._member_selector(node, method, args)
        return method

    ## Apply a method's writes to the invoked receiver, following local calls once.
    ## 将方法写入应用到实际接收者，每个被调用的本地方法至多展开一次。
    #
    #  @param receivers Receiver alternatives captured at the call.
    #  @param name Invoked member, including implicit constructor initialization.
    #  @return None.
    def _apply_inheritance_method(self, receivers, name):
        for receiver in receivers:
            if not isinstance(receiver, ClassValue):
                continue
            key = receiver.class_key
            methods = self._inheritance_classes[key].methods
            # A later declaration can implement a helper called from __init__.
            # 构造器调用的辅助方法可能在类体后面才定义。
            if (not isinstance(receiver.construction, ast.Call)
                    and self._inheritance_class_key(self.current_scope().parent) == key):
                caller = methods.get(self.current_scope().name)
                if caller is not None:
                    caller.calls.add((None, name))
                    continue
            # A super call fixes where lookup starts but keeps the actual receiver.
            # super 调用固定查找起点，方法执行时仍使用实际接收者。
            pending = [(key, name)]
            seen = set()
            while pending:
                owner, target = pending.pop()
                method = self._inheritance_classes[owner].methods.get(target)
                if method is None or method.binding_key in seen:
                    continue
                seen.add(method.binding_key)
                pending.extend((key if start is None else start, member)
                               for start, member in method.calls)
                closure = method.closure
                if closure is None:
                    continue
                actuals = {}
                if closure.positional and method.descriptor != "staticmethod":
                    if method.descriptor == "classmethod":
                        actuals[closure.positional[0]] = (ClassValue(key),)
                    elif receiver.construction is not None:
                        actuals[closure.positional[0]] = (receiver,)
                self._apply_inheritance_closure(closure, actuals)

    ## Record the members supplied by an assignment to an instance namespace.
    ## 记录赋给实例命名空间的成员。
    #
    #  @param target Assignment target.
    #  @param value Assigned dictionary or unknown expression.
    #  @return True if this assignment replaced a member namespace.
    def _inheritance_namespace_assignment(self, target, value):
        if not isinstance(target, ast.Attribute) or target.attr != "__dict__":
            return False
        for member in _namespace_keys(value):
            self._inheritance_mutate(target.value, member)
        return True

    ## Handle mutating calls on a receiver namespace or a direct alias.
    ## 处理接收者命名空间及其直接别名上的修改调用。
    #
    #  @param node Call expression with a possible member receiver.
    #  @param receivers Receiver identities captured before argument evaluation.
    #  @return True for a recognized namespace mutation.
    def _inheritance_namespace_call(self, node, receivers):
        namespaces = tuple(value for value in receivers if isinstance(value, MemberNamespace))
        if not namespaces or not isinstance(node.func, ast.Attribute):
            return False
        name = node.func.attr
        if name in ("update", "__ior__"):
            members = {kw.arg for kw in node.keywords}
            for arg in node.args:
                members.update(_namespace_keys(arg))
        elif name in ("pop", "setdefault", "__setitem__", "__delitem__") and node.args:
            members = {_literal_name(node.args[0])}
        elif name in ("clear", "popitem"):
            members = {None}
        else:
            return False
        for member in members:
            self._write_inheritance_values(namespaces, member)
        return True

    ## Initialize transient facts for one source visit.
    ## 初始化单次源码访问的临时事实。
    #
    #  @return None.
    def _init_local_inheritance(self):
        self._inheritance_classes = {}
        self.member_results = {}
        self._member_assignments = {}
        self._pending_member_calls = {}
        self._inheritance_expressions = {}
        self._inheritance_elements = {}
        self._inheritance_writes = set()
        self._instance_fields = {}
        self._field_producers = {}
        self._inheritance_lexical = {}
        self._inheritance_bodies = []
        self._inheritance_paths = []
        self._inheritance_deferred = []
        self._inheritance_guard_scopes = {}
        self._inheritance_module_wildcard = False
        self._inheritance_module_rebinds = set()

    ## Resolve a name using live ownership bindings and lexical shadowing.
    ## 使用当前归属绑定与词法遮蔽查找名称。
    #
    #  @param name Source spelling of the name.
    #  @return Binding and its owning scope, or two None values.
    def _inheritance_binding(self, name):
        current = self.current_scope()
        for scope in reversed(self.scope_stack):
            if scope is not current and scope.kind == SCOPE_CLASS:
                continue
            lexical = self._inheritance_lexical.get(id(scope))
            binding = scope.receiver_binding(name)
            if binding is not None:
                return binding, scope
            if lexical and name in lexical.globals:
                return self.module_scope.bindings.get(name), self.module_scope
            if name in self._mapping_local_names.get(id(scope), ()):
                return None, scope
        return None, None

    ## Read inheritance or import evidence from one exact binding.
    ## 从一个确定的绑定读取继承或导入证据。
    #
    #  @param name Source name or dotted import root.
    #  @return Candidate values attached to the binding.
    def _inheritance_name_values(self, name):
        binding, scope = self._inheritance_binding(name)
        values = self._inheritance_binding_values(name, binding, scope)
        if (not values or not self._inheritance_bodies
                or scope.kind not in (SCOPE_FUNCTION, SCOPE_MODULE)
                or self._inheritance_bodies[-1].scope is scope):
            return values
        return self._captured_receivers(values, scope, name)

    ## Preserve the binding that supplies a free name or a default argument.
    ## 保留提供自由变量或默认参数的绑定。
    #
    #  @param values Current receiver identities.
    #  @param scope Scope providing the binding.
    #  @param name Captured name.
    #  @return Alternatives to validate at invocation.
    def _captured_receivers(self, values, scope, name):
        captured = []
        for value in values:
            if isinstance(value, ClassValue):
                value = replace(value, capture=(id(scope), name, value.construction))
            elif isinstance(value, (InheritedAttribute, DeclaredMember, MethodReference,
                                    SelectorKey)):
                value = replace(value, capture=(id(scope), name, None))
            captured.append(value)
        return tuple(captured)

    ## Decode one of the ownership scope's bindings.
    ## 解读归属作用域中的一个绑定。
    #
    #  @param name Source name.
    #  @param binding Binding reached in its lexical scope.
    #  @param scope Scope that owns the binding.
    #  @return Candidate identities.
    def _inheritance_binding_values(self, name, binding, scope):
        if binding is None:
            return ()
        if binding.inheritance_values is not None:
            return binding.inheritance_values
        key = self._binding_key(binding)
        path = self._import_binding_sources.get(key) if binding.binding_kind == "import" else None
        if path:
            return (ImportedBase(path, id(scope), name, key),)
        if binding.container_kind and binding.source == "python":
            return (BuiltinValue(binding.container_kind),)
        return ()

    ## Read identity of an expression already visited by the ownership visitor.
    ## 读取归属访问器已访问表达式的身份。
    #
    #  @param node Source expression.
    #  @return Candidate values without executing source code.
    def _inheritance_values(self, node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return (SelectorKey(node.value),)
        if isinstance(node, ast.Name):
            return self._inheritance_name_values(node.id)
        if isinstance(node, ast.Attribute):
            values = self._inheritance_values(node.value)
            if not values:
                # Dotted imports use their full spelling in the shared import table.
                # 共享导入表按完整名称记录点式导入。
                dotted = self._attribute_name(node)
                if dotted:
                    root, _, _ = dotted.partition(".")
                    binding, scope = self._inheritance_binding(root)
                    if binding is None:
                        imported, owner = self._inheritance_binding(dotted)
                        if scope is None or scope is owner:
                            return self._inheritance_binding_values(dotted, imported, owner)
            return tuple(self._inheritance_attribute(value, node.attr) for value in values)
        if isinstance(node, ast.Subscript) and self._inheritance_classes:
            name = _literal_name(node.slice)
            if name is not None:
                return self._namespace_members(self._inheritance_values(node.value), name)
        if isinstance(node, (ast.Call, ast.NamedExpr, ast.IfExp, ast.Lambda)):
            return self._inheritance_expressions.get(node, ())
        kinds = {ast.Dict: "dict", ast.List: "list", ast.Set: "set", ast.Tuple: "tuple"}
        if type(node) in kinds:
            if node in self._inheritance_expressions:
                return self._inheritance_expressions[node]
            return (BuiltinValue(kinds[type(node)]),)
        return ()

    ## Extend an import path or resolve a supported member alias.
    ## 扩展导入路径或解析受支持的成员别名。
    #
    #  @param value Receiver candidate.
    #  @param name Attribute name.
    #  @return Converted identity or None.
    def _inheritance_attribute(self, value, name):
        if name == "__dict__" and isinstance(
                value, (ImportedBase, ClassValue, DeclaredMember, InheritedAttribute)):
            return MemberNamespace(value)
        if isinstance(value, ImportedBase):
            return replace(value, path=value.path + "." + name)
        if name == "__class__" and isinstance(value, ClassValue) and value.construction:
            return ClassValue(value.class_key)
        if isinstance(value, ClassValue):
            if value.construction and self._instance_fields:
                member = self._instance_fields.get((value, name))
                if member is not None and not self._member_was_changed(
                        ClassValue(value.class_key), name):
                    return member
            return self._class_attribute_value(value, name)
        return None

    ## Register a source class using the same binding later used at receiver lookup.
    ## 使用接收者查询将复用的同一绑定登记源码类。
    #
    #  @param binding Binding created for this class.
    #  @param bases Base values evaluated before binding the new class name.
    #  @return Class facts to populate during the main class visit.
    def _register_inheritance_class(self, binding, bases):
        key = self._binding_key(binding)
        parent_key = None
        if len(bases) == 1 and isinstance(bases[0], ClassValue):
            # A registered parent always precedes the new lexical class binding.
            # 已登记的父类在当前类绑定之前创建，后续重名定义不会改写父链。
            parent = bases[0]
            parent_key = parent.class_key
            bases = self._inheritance_classes[parent_key].bases
            if parent.capture and self._inheritance_bodies:
                read = ParentRead(parent)
                self._inheritance_bodies[-1].reads.append(read)
                bases = tuple(replace(base, parent_reads=(*base.parent_reads, read))
                              if isinstance(base, ImportedBase) else base for base in bases)
        guarded = []
        for base in bases:
            if (parent_key is None and isinstance(base, ImportedBase)
                    and base.scope_id != id(self.current_scope())):
                for scope in self.scope_stack:
                    if id(scope) == base.scope_id:
                        self._inheritance_guard_scopes[id(scope)] = scope
                        break
                base = replace(base, guarded=True)
            guarded.append(base)
        resolve_inherited = bool(bases) and self.current_scope().kind == SCOPE_FUNCTION
        self._inheritance_classes[key] = ClassFacts(tuple(guarded), resolve_inherited, parent_key)
        binding.inheritance_values = (ClassValue(key),)
        return self._inheritance_classes[key]

    ## Iterate the finite chain of earlier single-base definitions.
    ## 依次访问较早定义的单继承父链，并防止环路。
    #
    #  @param key Starting class binding.
    #  @return Class identities including the starting class.
    def _class_lineage(self, key):
        seen = set()
        while key is not None and key not in seen:
            seen.add(key)
            yield ClassValue(key)
            key = self._inheritance_classes[key].parent_key

    ## Resolve a builtin through its lexical binding or a proven builtins import.
    ## 通过词法绑定或经过验证的 builtins 导入识别内置名称。
    #
    #  @param node Callable or decorator expression.
    #  @return Builtin name or None when shadowed, absent or ambiguous.
    def _native_callable_name(self, node):
        if isinstance(node, ast.Name) and self._inheritance_binding(node.id) == (None, None):
            return node.id if _is_builtin(node.id) else None
        if isinstance(node, ast.Attribute) and not _is_builtin(node.attr):
            return None
        if isinstance(node, (ast.Name, ast.Attribute)):
            values = self._inheritance_values(node)
            if len(values) == 1 and isinstance(values[0], ImportedBase):
                prefix, _, name = values[0].path.rpartition(".")
                if prefix == "builtins" and not _may_be_patched(
                        prefix, name, self._inheritance_import_patches()):
                    return name
        return None

    ## Resolve a builtin decorator without trusting its spelling.
    ## 依据绑定识别内置装饰器。
    #
    #  @param node Decorator expression.
    #  @return Supported descriptor name or None.
    def _native_inheritance_descriptor(self, node):
        name = self._native_callable_name(node)
        return name if name in ("staticmethod", "classmethod") else None

    ## Distinguish a builtin attribute write from an arbitrary callback.
    ## 区分内置属性写入与任意回调。
    #
    #  @param node Call expression.
    #  @param native Resolved builtin callable name.
    #  @return Modified receiver and member, or None for an opaque call.
    def _attribute_mutation(self, node, native):
        func = node.func
        if native in ("setattr", "delattr") and len(node.args) >= 2:
            return node.args[0], _literal_name(node.args[1])
        if isinstance(func, ast.Attribute) and func.attr in ("__setattr__", "__delattr__"):
            if self._native_callable_name(func.value) in ("object", "type"):
                if len(node.args) >= 2:
                    return node.args[0], _literal_name(node.args[1])
            elif len(node.args) == (2 if func.attr == "__setattr__" else 1):
                return func.value, _literal_name(node.args[0])
        return None

    ## Publish the identity of a constructor expression or a known builtin result.
    ## 发布构造表达式或已知内置结果的身份。
    #
    #  @param node Call expression.
    #  @param callees Target identities captured before visiting the arguments.
    #  @param native Builtin identity captured at the same point.
    #  @return None.
    def _inheritance_constructor(self, node, callees, native):
        values = []
        for callee in callees:
            value = None
            if isinstance(callee, ClassValue) and not callee.construction:
                cls = self._inheritance_classes[callee.class_key]
                lineage = set(self._class_lineage(callee.class_key))
                changed = {name for owner, name in self._inheritance_writes if owner in lineage}
                blockers = (None, "__new__", "__getattribute__", "__getattr__", "__setattr__")
                if cls.members.isdisjoint(blockers) and changed.isdisjoint(
                        {None} | _CONSTRUCTION_HOOKS):
                    value = ClassValue(callee.class_key, node, callee.capture)
                    self._apply_inheritance_method((value,), "__init__")
            values.append(value)
        if any(values):
            self._inheritance_expressions[node] = tuple(values)
        elif native in ("dict", "list", "set", "tuple", "str"):
            self._inheritance_expressions[node] = (BuiltinValue(native),)

    ## Capture literal elements as the main visitor evaluates them, before later rebindings.
    ## 在主访问器逐个求值字面量元素时记录身份，避免后续重绑污染先前元素。
    #
    #  @param node Literal container or starred argument.
    #  @param fields Optional list for collecting sources of items being unpacked.
    #  @return None.
    def _visit_inheritance_literal(self, node, fields=None):
        if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
            self.generic_visit(node)
            return
        if isinstance(node, ast.Dict):
            items = (item for pair in zip(node.keys, node.values) for item in pair if item)
        elif isinstance(node, ast.Starred):
            items = (node.value,)
        else:
            items = node.elts
        elements = []
        for item in items:
            if fields is not None:
                fields.append(self._assignment_right_source(item) or self._value_source(item))
            self.visit(item)
            elements.append(self._inheritance_assignment_value(item))
        if any(values or children for values, children in elements):
            self._inheritance_elements[node] = tuple(elements)
            self._guard_container_items(node, elements)

    visit_List = visit_Tuple = visit_Set = visit_Dict = visit_Starred = _visit_inheritance_literal

    ## Capture assignment identity before any target is rebound.
    ## 在任何目标重新绑定前捕获赋值身份。
    #
    #  @param value Visited RHS expression.
    #  @return Direct values and captured positional elements, if present.
    def _inheritance_assignment_value(self, value):
        values = self._inheritance_values(value)
        if not any(values) and (self._inheritance_bodies or self._result_call_guards):
            values = self._result_origins(value) or values
        if len(values) == 1 and isinstance(values[0], ImportedBase):
            values = (self._defer_import(value, values[0]),)
        elif (values == (None,) and isinstance(value, ast.Attribute)
              and self._inheritance_classes):
            receivers = self._inheritance_values(value.value)
            if len(receivers) == 1 and isinstance(receivers[0], InheritedAttribute):
                attribute = receivers[0]
                origins = self._member_origins(attribute, value.attr)
                if len(origins) == 1 and isinstance(origins[0], ImportedBase):
                    ref = MethodReference(attribute, value.attr, origins)
                    if self._inheritance_bodies and self._receiver_capture(ref):
                        read = MethodRead(ref)
                        self._inheritance_bodies[-1].reads.append(read)
                        ref = replace(ref, read=read)
                    values = (ref,)
        return values, self._inheritance_elements.get(value, ())

    ## Bind a visited assignment target to the captured RHS identity.
    ## 将已访问的赋值目标关联到已捕获的右值身份。
    #
    #  @param target Assignment target.
    #  @param rhs Captured assignment identity.
    #  @param value Original RHS for escape detection.
    #  @return None.
    def _inheritance_assignment(self, target, rhs, value):
        values, elements = rhs
        if isinstance(target, ast.Name):
            self._set_inheritance_values(target.id, values)
            if values:
                self._remember_result_alias(target, values)
            if len(values) == 1:
                self._remember_import_alias(target, values[0])
            if (len(values) == 1 and isinstance(values[0], DeclaredMember)
                    and self.current_scope().kind != SCOPE_CLASS):
                position = (target.lineno, target.col_offset, target.id)
                self._member_assignments[position] = values[0]
            if isinstance(value, ast.Name) and values:
                for path in self._inheritance_paths:
                    if path.track_changes and path.scope is self.current_scope():
                        path.aliases[target.id] = path.aliases.get(value.id, value.id)
            if isinstance(value, (ast.List, ast.Tuple, ast.Dict, ast.Set)):
                self._inheritance_escape(value)
        elif isinstance(target, ast.Attribute) and self._bind_instance_field(target, value, values):
            return
        elif (isinstance(target, (ast.Tuple, ast.List)) and values
              and all(isinstance(v, GuardedResult) for v in values)):
            for child in target.elts:
                self._inheritance_assignment(child, rhs, value)
        elif (isinstance(target, (ast.Tuple, ast.List))
              and isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts)):
            elements = elements or (((), ()),) * len(target.elts)
            for child, item, expr in zip(target.elts, elements, value.elts):
                if isinstance(child, (ast.Attribute, ast.Subscript)):
                    if not self._inheritance_namespace_assignment(child, expr):
                        self._inheritance_store(child)
                else:
                    self._inheritance_assignment(child, item, expr)
        else:
            self._invalidate_inheritance_target(target)
            self._inheritance_escape(value)

    ## Attach private inheritance evidence to a binding created by the visitor.
    ## 将私有继承证据附加到主访问器创建的绑定。
    #
    #  @param name Target name.
    #  @param values Inheritance values, possibly empty.
    #  @param scope Explicit scope for an observed closure rebind.
    #  @return None.
    def _set_inheritance_values(self, name, values, scope=None):
        scope = scope if scope is not None else self.current_scope()
        binding = scope.bindings.get(name)
        if binding is not None:
            self._note_inheritance_binding(scope, name)
            scope.bindings[name] = replace(binding, inheritance_values=values)

    ## Record a visible member write by object identity.
    ## 按对象身份记录可见的成员写入。
    #
    #  @param receiver Object or namespace expression.
    #  @param member Written member, or None when its spelling is unknown.
    #  @return None.
    def _inheritance_mutate(self, receiver, member):
        if isinstance(receiver, ast.Name):
            for path in self._inheritance_paths:
                if path.scope is self.current_scope() and path.track_changes:
                    path.mutations.add((path.aliases.get(receiver.id, receiver.id), member))
        if self._inheritance_bodies:
            root = _attribute_root(receiver)
            if isinstance(root, ast.Name):
                _, scope = self._inheritance_binding(root.id)
                attributes = []
                while isinstance(receiver, ast.Attribute):
                    attributes.append(receiver.attr)
                    receiver = receiver.value
                capture = (id(scope), root.id, tuple(reversed(attributes)), member)
                self._record_inheritance_capture(scope, capture)
                values = self._inheritance_name_values(root.id)
                for attr in reversed(attributes):
                    values = tuple(self._inheritance_attribute(value, attr) for value in values)
                self._write_inheritance_values(values, member)
                return
        self._write_inheritance_values(self._inheritance_values(receiver), member)

    ## Register a free receiver write for evaluation when its function is called.
    ## 登记自由接收者写入，待所属函数被调用时求值。
    #
    #  @param scope Scope providing the receiver.
    #  @param capture Receiver name, attributes and affected member.
    #  @return None.
    def _record_inheritance_capture(self, scope, capture):
        if scope is None or not self._inheritance_bodies:
            return
        body = self._inheritance_bodies[-1]
        if scope is body.scope:
            binding = scope.receiver_binding(capture[1])
            if binding is not None and binding.binding_kind == "parameter":
                body.captures.add(capture)
            return
        for active in self.scope_stack:
            if active is body.scope:
                break
            if active is scope:
                body.captures.add(capture)
                break

    ## Apply a member write to resolved receiver candidates.
    ## 将成员写入应用到已解析的接收者候选。
    #
    #  @param values Receiver alternatives.
    #  @param member Affected member or None.
    #  @return None.
    def _write_inheritance_values(self, values, member):
        for value in values:
            if isinstance(value, MemberNamespace):
                value = value.owner
            if isinstance(value, ImportedBase):
                self._add_inheritance_write((value.path, member))
            elif isinstance(value, (InheritedAttribute, DeclaredMember)):
                if isinstance(value, InheritedAttribute):
                    value = InheritedAttribute(ClassValue(value.receiver.class_key), value.name)
                else:
                    value = replace(value, typed=False, lookup_index=-1, read=None)
                self._add_inheritance_write((value, None if member == "__dict__" else member))
            elif isinstance(value, ClassValue):
                if value.capture and self._inheritance_bodies:
                    scope_id, name, construction = value.capture
                    if value.construction is construction:
                        self._inheritance_bodies[-1].captures.add((scope_id, name, (), member))
                self._add_inheritance_write((value, None if member == "__dict__" else member))

    ## Invalidate tracked values exposed to an unmodeled consumer.
    ## 使传递给未建模使用方的值失效。
    #
    #  @param node Possibly exposed expression.
    #  @return None.
    def _inheritance_escape(self, node):
        if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Starred)):
            pending = list(self._inheritance_elements.get(node, ()))
            while pending:
                values, children = pending.pop()
                self._write_inheritance_values(values, None)
                pending.extend(children)
        elif len(self.scope_stack) > 1:
            self._inheritance_mutate(node, None)

    ## Visit target expressions once and defer unpacked writes until earlier names bind.
    ## 仅访问一次目标表达式，解包时按从左到右的绑定顺序登记写入。
    #
    #  @param target Assignment target.
    #  @param value Corresponding right-hand expression.
    #  @return None.
    def _visit_inheritance_target(self, target, value):
        if (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List))
                and len(target.elts) == len(value.elts)):
            for child, item in zip(target.elts, value.elts):
                if isinstance(child, (ast.Attribute, ast.Subscript)):
                    self.generic_visit(child)
                else:
                    self._visit_inheritance_target(child, item)
        elif isinstance(target, ast.Attribute) and target.attr == "__dict__":
            self.visit(target.value)
            self._inheritance_namespace_assignment(target, value)
        else:
            self.visit(target)

    ## Handle an attribute or subscript store already visited by the main visitor.
    ## 处理主访问器已访问的属性或下标写入。
    #
    #  @param node Store or delete target.
    #  @return None.
    def _inheritance_store(self, node):
        if isinstance(node, ast.Attribute):
            self._inheritance_mutate(node.value, node.attr)
        elif isinstance(node, ast.Subscript) and any(
                isinstance(value, MemberNamespace)
                for value in self._inheritance_values(node.value)):
            self._inheritance_mutate(node.value, _literal_name(node.slice))

    ## Capture each argument before a later argument can rebind its name.
    ## 在后续实参可能重新绑定名称前记录各个实参的身份。
    #
    #  @param node Call expression.
    #  @param callees Call target alternatives before argument evaluation.
    #  @param native Builtin identity at the call.
    #  @return None.
    def _visit_inheritance_arguments(self, node, callees, native):
        self.visit(node.func)
        record = self._pending_member_calls.pop(node, None)
        if record is not None:
            if self._inheritance_bodies or self._result_call_guards:
                origins = self._result_origins(node.func)
                if origins:
                    self._result_consumers.append((record, tuple(v.position for v in origins)))
            self._snapshot_inheritance_member(node, record)
            self._defer_inheritance_member(record)
        if isinstance(node.func, ast.Lambda):
            callees = self._inheritance_values(node.func)
        receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
        receivers = self._inheritance_values(receiver) if receiver is not None else ()
        mutation = self._attribute_mutation(node, native)
        local_call = any(isinstance(callee, ClosureEffects) for callee in callees)
        arguments = []
        for arg in node.args:
            self.visit(arg)
            values = self._inheritance_values(arg)
            arguments.append(values or (self._result_origins(arg) if local_call else ()))
        keywords = []
        for keyword in node.keywords:
            self.visit(keyword)
            values = self._inheritance_values(keyword.value)
            keywords.append(values or (self._result_origins(keyword.value) if local_call else ()))
        if (record is not None and len(callees) == 1 and isinstance(callees[0], ClassValue)
                and callees[0].construction is None):
            # The callee is fixed before argument evaluation, but its hooks can still change.
            # 实参求值前已经锁定被调用类，求值期间仍可能修改构造方法。
            bases = self._constructor_origins(callees[0])
            if bases != (None,):
                record["function_local_member"] = bases, None
                record["_inheritance_receiver_values"] = callees
                self._defer_inheritance_member(record)
        if self._inheritance_classes:
            self._capture_member_expression(node, native, receivers, arguments)
        if native in ("super", "getattr", "vars", "isinstance", "issubclass"):
            return
        if mutation:
            target, member = mutation
            initial = receivers if target is receiver else arguments[0]
            if initial == self._inheritance_values(target):
                self._inheritance_mutate(target, member)
            else:
                self._write_inheritance_values(initial, member)
            return
        if self._inheritance_namespace_call(node, receivers):
            return
        if receivers:
            self._apply_inheritance_method(receivers, node.func.attr)
        for callee in callees:
            if isinstance(callee, ClosureEffects):
                actuals = dict(zip(callee.positional, arguments))
                actuals.update((kw.arg, item) for kw, item in zip(node.keywords, keywords))
                if any(isinstance(arg, ast.Starred) for arg in node.args):
                    actuals[None] = ()
                self._apply_inheritance_closure(callee, actuals)
                if callee.inputs or callee.returns:
                    self._link_result_guards(node, callee, actuals)
        if callees and all(isinstance(callee, ClosureEffects) for callee in callees):
            return
        args = [*node.args, *(item.value for item in node.keywords)]
        for arg, values in zip(args, arguments + keywords):
            if values and arg not in self._inheritance_elements:
                self._write_inheritance_values(values, None)
            else:
                self._inheritance_escape(arg)

    ## Check a saved callable or the attribute read that still has to execute.
    ## 区分已保存的可调用对象与尚待执行的属性读取，并检查对应绑定。
    #
    #  @param ref Method alias used by a deferred body.
    #  @param bindings Live bindings at invocation, or None for the final module state.
    #  @return Whether the same callable can still be obtained.
    def _valid_method_reference(self, ref, bindings=None):
        attribute = ref.attribute
        captured = ref if ref.capture else attribute if attribute.capture else attribute.receiver
        if not captured.capture:
            return True
        if bindings is None:
            if not self._stable_module_binding(captured):
                return False
        else:
            scope_id, name, construction = captured.capture
            expected = captured
            if isinstance(captured, ClassValue):
                expected = ClassValue(captured.class_key, construction)
            if bindings(scope_id, name) != (expected,):
                return False
        if ref.capture:
            # The binding already holds the method, independent of later attribute writes.
            return True
        if ref.method:
            return self._member_origins(attribute, ref.method) == ref.origins
        return bool(attribute.capture) or not self._member_was_changed(
            attribute.receiver, attribute.name)

    ## Resolve a deferred member read using the binding at a direct invocation.
    ## 按直接调用时的绑定解析延迟的成员读取。
    #
    #  @param record Call inside the invoked body.
    #  @param bindings Lookup for live closure variables or supplied arguments.
    #  @return None.
    def _resolve_inheritance_read(self, record, bindings):
        original, method = record["function_local_member"]
        selection = record.get("_selected_member")
        if selection:
            member, _ = selection
            if self._member_was_changed(ClassValue(member.class_key), member.name):
                record.pop("_selected_member", None)
        key = record.get("_selection_key")
        if key and key.capture:
            scope_id, name, _ = key.capture
            if bindings(scope_id, name) != (SelectorKey(key.name),):
                record.pop("_selected_member", None)
        origins = []
        if "super_base_path" in record:
            # The base expression runs in the enclosing function, before its later effects.
            # 基类表达式在外围函数执行时求值，不能由其后续副作用追溯覆盖。
            patches = self._inheritance_import_patches()
            parent = record.get("_super_parent")
            changed = parent is not None and self._member_was_changed(parent, method)
            for value in original:
                if isinstance(value, ImportedBase):
                    if value.read:
                        # Once observed, each live base is checked against its own patches.
                        if not value.read.observed and _may_be_patched(value.path, method, patches):
                            value = None
                    elif (self._valid_inheritance_origin(value, method, patches)
                          and not _may_be_patched(value.path, method, patches)):
                        value = replace(value, guarded=False)
                    else:
                        value = None
                origins.append(None if changed else value)
        for receiver in record["_inheritance_receiver_values"]:
            if isinstance(receiver, MethodReference):
                valid = self._valid_method_reference(receiver, bindings)
                values = (receiver,) if valid else (None,)
            elif isinstance(receiver, (InheritedAttribute, DeclaredMember)):
                values = self._live_member_receiver(receiver, bindings)
            elif not isinstance(receiver, ClassValue) or not receiver.capture:
                values = (receiver,)
            else:
                scope_id, name, construction = receiver.capture
                values = bindings(scope_id, name)
                if construction is None and receiver.construction is not None:
                    # A captured class name is looked up when the constructor runs.
                    # 延迟执行的构造调用依赖调用当时的类绑定。
                    expected = ClassValue(receiver.class_key)
                    values = (receiver,) if values == (expected,) else ()
            for value in values or (None,):
                for origin in self._inheritance_member(value, method):
                    if isinstance(origin, ImportedBase) and origin.guarded and not origin.read:
                        scope = self._inheritance_guard_scopes[origin.scope_id]
                        if scope.kind == SCOPE_FUNCTION:
                            candidates = bindings(origin.scope_id, origin.name)
                            valid = candidates and all(
                                isinstance(item, ImportedBase)
                                and item.binding_key == origin.binding_key for item in candidates)
                            origin = replace(origin, guarded=False) if valid else None
                    origins.append(origin)
        # Keep writes and control-flow blockers that precede the read inside the body.
        # 保留函数体内部在读取前发生的写入及控制流阻断。
        if None in original and origins != ["python"]:
            origins.append(None)
        previous = record.get("_inheritance_invoked", ())
        record["_inheritance_invoked"] = merge_values((*previous, *origins))

    ## Resolve closure effects against live enclosing binding versions.
    ## 使用外围作用域的当前绑定版本解析闭包副作用。
    #
    #  @param callee Effect summary for the directly called function.
    #  @param actuals Argument identities evaluated at the call site.
    #  @return None.
    def _apply_inheritance_closure(self, callee, actuals):
        scopes = {id(scope): scope for scope in self.scope_stack}
        parameters = dict(callee.defaults)
        if None in actuals:
            parameters.clear()
        parameters.update(actuals)

        ## Read a captured value in its original lexical scope.
        ## 在原词法作用域中读取捕获值。
        #
        #  @param scope_id Defining scope identity.
        #  @param name Source name.
        #  @return Available alternatives.
        def bindings(scope_id, name):
            if scope_id == callee.scope_id:
                return parameters.get(name, ())
            scope = scopes.get(scope_id)
            if scope is None:
                return ()
            return self._inheritance_binding_values(name, scope.receiver_binding(name), scope)

        for index in callee.reads:
            if isinstance(index, MethodRead):
                capture = self._receiver_capture(index.reference)
                if (self._inheritance_bodies and capture[0] in scopes
                        and capture[0] not in (callee.scope_id, id(self.current_scope()))):
                    self._inheritance_bodies[-1].reads.append(index)
                    continue
                index.observed = True
                index.valid &= self._valid_method_reference(index.reference, bindings)
                continue
            if isinstance(index, ImportRead):
                self._observe_import(index, bindings)
                continue
            if isinstance(index, (MemberRead, ParentRead)):
                self._check_member_read(index, callee, scopes, bindings)
                continue
            record = self._inheritance_deferred[index]
            # A wrapper body cannot freeze a variable owned by an outer function.
            # 转调函数定义时，不能提前固定其外层函数的自由变量。
            if self._inheritance_bodies:
                caller = self._inheritance_bodies[-1]
                captures = [self._receiver_capture(value)
                            for value in record["_inheritance_receiver_values"]]
                if record.get("_selection_key"):
                    captures.append(record["_selection_key"].capture)
                if any(item and item[0] in scopes
                       and item[0] not in (callee.scope_id, id(caller.scope))
                       for item in captures):
                    caller.reads.append(index)
                    continue
            self._resolve_inheritance_read(record, bindings)
        for write in callee.writes:
            self._add_inheritance_write(write)
        for scope_id, name, attributes, member in callee.captures:
            scope = scopes.get(scope_id)
            values = bindings(scope_id, name)
            for attribute in attributes:
                values = tuple(self._inheritance_attribute(value, attribute) for value in values)
            self._write_inheritance_values(values, member)
            self._record_inheritance_capture(scope, (scope_id, name, attributes, member))
        for scope_id, name in callee.rebinds:
            scope = scopes.get(scope_id)
            if scope is not None:
                self._set_inheritance_values(name, (None,), scope)

    ## Find a unique inherited constructor candidate without attributing the local call.
    ## 查找唯一的继承构造来源，保留调用自身的本地归属。
    #
    #  @param value Class binding observed at the call.
    #  @return One imported base or a blocker.
    def _constructor_origins(self, value):
        if not isinstance(value, ClassValue) or value.construction is not None:
            return (None,)
        cls = self._inheritance_classes[value.class_key]
        if (len(cls.bases) != 1 or not isinstance(cls.bases[0], ImportedBase)
                or not cls.members.isdisjoint(_CONSTRUCTOR_METHODS)):
            return (None,)
        for method in _CONSTRUCTOR_METHODS:
            if (self._member_was_changed(value, method)
                    or self._external_member_paths(cls, method) != cls.bases):
                return (None,)
        return cls.bases

    ## Resolve one callable member from a class or constructed instance.
    ## 根据类或构造实例解析一个可调用成员。
    #
    #  @param value Receiver alternative.
    #  @param method Called member name, or None for implicit construction.
    #  @return Candidate paths, None for a blocker, or reserved local/Python markers.
    def _inheritance_member(self, value, method):
        if method is None:
            return self._constructor_origins(value)
        if isinstance(value, MethodReference):
            return value.origins or value.attribute.callable_origins or (None,)
        if isinstance(value, (InheritedAttribute, DeclaredMember)):
            return self._member_origins(value, method)
        if isinstance(value, BuiltinValue):
            return ("python",) if _has_builtin_shape_method(value.kind, method) else (None,)
        if not isinstance(value, ClassValue):
            return (None,)
        cls = self._inheritance_classes[value.class_key]
        if self._member_was_changed(value, method):
            return (None,)
        if method in cls.methods:
            return ("",)
        if method in cls.members:
            return (None,)
        return self._external_member_paths(cls, method)

    ## Look up an inherited callable through the class definition's import snapshot.
    ## 依据类定义时的导入快照查找继承的可调用成员。
    #
    #  @param cls Single-inheritance class facts.
    #  @param method Requested member.
    #  @return Candidate imported bases or blockers.
    def _external_member_paths(self, cls, method):
        patches = self._inheritance_import_patches()
        return tuple(base if isinstance(base, ImportedBase) and not _may_be_patched(
            base.path, method, patches) else None for base in cls.bases) or (None,)

    ## Check writes to this member on the class and on its specific instance.
    ## 检查类及特定实例上对当前成员的写入。
    #
    #  @param value Class or instance identity.
    #  @param method Requested member.
    #  @return Whether a write can affect this lookup.
    def _member_was_changed(self, value, method):
        if any((owner, name) in self._inheritance_writes
               for owner in self._class_lineage(value.class_key)
               for name in {None, method} | _LOOKUP_HOOKS):
            return True
        return value.construction is not None and any(
            (value, name) in self._inheritance_writes for name in (None, method, "__class__"))

    ## Extract path-keyed import writes from the current effect set.
    ## 从当前副作用集合提取按导入路径索引的写入。
    #
    #  @return Import paths and affected members.
    def _inheritance_import_patches(self):
        return [(owner, name) for owner, name in self._inheritance_writes
                if isinstance(owner, str)]

    ## Capture inherited member evidence directly at an ownership call site.
    ## 直接在归属调用点捕获继承成员证据。
    #
    #  @param node Call containing a simple receiver.
    #  @param location Internal call metadata.
    #  @return None.
    def _snapshot_inheritance_member(self, node, location):
        if isinstance(node.func, ast.Name):
            self._snapshot_method_reference(node, location)
            return
        if not self._inheritance_classes or not isinstance(node.func, ast.Attribute):
            return
        receiver = node.func.value
        if not isinstance(receiver, (ast.Name, ast.NamedExpr, ast.Attribute, ast.Call,
                                     ast.Subscript)):
            return
        values = self._inheritance_values(receiver)
        method = node.func.attr
        if (location.get("receiver_container_kind") and location.get("top") == "python"
                and len(values) == 1 and isinstance(values[0], InheritedAttribute)):
            return
        if not any(isinstance(value, (DeclaredMember, InheritedAttribute)) for value in values):
            if not isinstance(receiver, (ast.Name, ast.NamedExpr, ast.Call)):
                return
            if not any(isinstance(value, ClassValue)
                       and (self._inheritance_classes[value.class_key].resolve_inherited
                            or (isinstance(receiver, ast.Call)
                                and self._inheritance_classes[value.class_key].bases))
                       and not isinstance(value.construction,
                                          (ast.FunctionDef, ast.AsyncFunctionDef))
                       for value in values):
                return
        origins = tuple(dict.fromkeys(
            path for value in values for path in self._inheritance_member(value, method)))
        if len(values) == 1 and isinstance(values[0], InheritedAttribute):
            self._capture_member_candidate(node, values[0], origins, method, location)
        # An instance attribute may store an unrelated object initialized by a base.
        # 实例属性可能存放基类初始化的其他对象，需有与声明对应的选择证据。
        if "_member_selection" not in location and any(
                isinstance(value, InheritedAttribute) and value.receiver.construction
                for value in values):
            return
        location["function_local_member"] = origins, method
        location["_inheritance_receiver_values"] = values

    ## Recover a previously selected callable using the binding at the invocation.
    ## 依据调用处的绑定还原先前取出的可调用成员。
    #
    #  @param node Call through a direct name.
    #  @param location Internal call metadata.
    #  @return None.
    def _snapshot_method_reference(self, node, location):
        values = self._inheritance_name_values(node.func.id)
        if len(values) == 1 and isinstance(values[0], MethodReference):
            ref = values[0]
            self._capture_member_candidate(node, ref.attribute, ref.origins, ref.method, location)
            if "_member_selection" in location:
                location["function_local_member"] = ref.origins, ref.method
                location["_inheritance_receiver_values"] = values
            return
        methods = {v.name for v in values if isinstance(v, InheritedAttribute)}
        if len(methods) != 1:
            return
        method = next(iter(methods))
        references = tuple(MethodReference(v) if isinstance(v, InheritedAttribute) else None
                           for v in values)
        origins = tuple(dict.fromkeys(origin for ref in references
                                      for origin in self._inheritance_member(ref, method)))
        location["function_local_member"] = origins, method
        location["_inheritance_receiver_values"] = references

    ## Identify the free binding that must still be live at invocation.
    ## 获取在调用时仍需有效的自由变量绑定。
    #
    #  @param value Receiver or attribute derived from a receiver.
    #  @return Capture details or an empty tuple.
    def _receiver_capture(self, value):
        if isinstance(value, MethodReference):
            if value.capture:
                return value.capture
            value = value.attribute
        if isinstance(value, InheritedAttribute):
            return value.capture or value.receiver.capture
        if isinstance(value, DeclaredMember) and value.read and not value.capture:
            return value.read.receiver.capture
        if isinstance(value, (ClassValue, DeclaredMember)):
            return value.capture
        return ()

    ## Remember a record for validation against final enclosing bindings.
    ## 记录调用以便用最终外围绑定验证。
    #
    #  @param record Completed ownership call record.
    #  @return None.
    def _defer_inheritance_member(self, record):
        evidence = record.get("function_local_member")
        if evidence is None:
            return
        selection = record.pop("_member_selection", None)
        if selection is not None:
            node, field, expected = selection
            selected = replace(field, lookup_index=len(self._inheritance_deferred))
            self._inheritance_expressions[node] = (selected,)
            record["_selected_member"] = field, expected
        captured = any(self._receiver_capture(value)
                       for value in record["_inheritance_receiver_values"])
        guarded = any(isinstance(base, ImportedBase) and base.guarded
                      and self._inheritance_guard_scopes[base.scope_id].kind == SCOPE_FUNCTION
                      for base in evidence[0])
        if "super_base_path" in record:
            if self._inheritance_bodies:
                self._inheritance_bodies[-1].reads.append(len(self._inheritance_deferred))
            if len(self._inheritance_bodies) >= 2 and any(
                    isinstance(base, ImportedBase) and base.guarded for base in evidence[0]):
                self._inheritance_bodies[-2].reads.append(len(self._inheritance_deferred))
        elif self._inheritance_bodies and (captured or guarded or (
                record.get("_selection_key") and record["_selection_key"].capture)):
            self._inheritance_bodies[-1].reads.append(len(self._inheritance_deferred))
        for path in self._inheritance_paths:
            if path.track_changes and path.scope is self.current_scope():
                name = record["func_name"].partition(".")[0]
                path.receivers[id(record)] = path.aliases.get(name, name)
        self._inheritance_deferred.append(record)

    ## Check an imported origin against late rebinding and visible module patches.
    ## 结合后续重新绑定及可见模块修改验证导入来源。
    #
    #  @param origin Imported receiver identity.
    #  @param method Member being used.
    #  @param patches Visible writes to imports.
    #  @return Whether the captured origin is still supported.
    def _valid_inheritance_origin(self, origin, method, patches):
        if any(not read.changed.isdisjoint({None, method} | _LOOKUP_HOOKS)
               for read in origin.parent_reads):
            return False
        if origin.read and origin.read.observed:
            return True
        if not origin.guarded:
            return True
        scope = self._inheritance_guard_scopes.get(origin.scope_id)
        if scope is None:
            return False
        binding = scope.bindings.get(origin.name)
        if binding is None or self._binding_key(binding) != origin.binding_key:
            return False
        if binding.inheritance_values is not None and not any(
                isinstance(value, ImportedBase) and value.binding_key == origin.binding_key
                for value in binding.inheritance_values):
            return False
        return scope.kind != SCOPE_MODULE or not (
            self._inheritance_module_wildcard
            or origin.name in self._inheritance_module_rebinds
            or _may_be_patched(origin.path, method, patches))

    ## Recheck a free name when no direct invocation was observed.
    ## 未观察到直接调用时，重新核对模块级自由变量。
    #
    #  @param value Captured binding.
    #  @return Whether the final module still supplies the expected value.
    def _stable_module_binding(self, value):
        scope_id, name, _ = value.capture
        if (scope_id != id(self.module_scope) or self._inheritance_module_wildcard
                or name in self._inheritance_module_rebinds):
            return False
        binding = self.module_scope.receiver_binding(name)
        live = self._inheritance_binding_values(name, binding, self.module_scope)
        return live == (replace(value, capture=()),)

    ## Require both construction hooks to retain one imported base across invocations.
    ## 所有已观察调用的两个构造方法都须保留相同的导入基类。
    #
    #  @param origins Candidate bases from constructor reads.
    #  @param patches Visible changes to imports.
    #  @return Unique imported path or an empty string.
    def _constructor_base_path(self, origins, patches):
        if len(origins) != 1 or not isinstance(origins[0], ImportedBase):
            return ""
        base = origins[0]
        paths = set()
        for method in _CONSTRUCTOR_METHODS:
            if not self._valid_inheritance_origin(base, method, patches):
                return ""
            if base.read and base.read.observed:
                paths.update(self._observed_paths(base, method))
            else:
                paths.add(base.path)
        return (paths.pop() or "") if len(paths) == 1 else ""

    ## Validate guarded imports and strip transient values from call records.
    ## 验证受保护的导入并移除调用记录中的临时值。
    #
    #  @return None.
    def _finish_inheritance(self):
        patches = self._inheritance_import_patches()
        for record in self._inheritance_deferred:
            origins, method = record.pop("function_local_member")
            invoked = record.pop("_inheritance_invoked", None)
            if invoked is not None:
                origins = invoked
            receivers = record.pop("_inheritance_receiver_values")
            record.pop("_super_parent", None)
            if method is None:
                if (receivers[0].capture and invoked is None
                        and (not self._stable_module_binding(receivers[0])
                             or self._constructor_origins(receivers[0]) == (None,))):
                    continue
                path = self._constructor_base_path(origins, patches)
                if path:
                    record["constructor_base"] = path
                continue
            selection = record.pop("_selected_member", None)
            for receiver in receivers:
                if (isinstance(receiver, DeclaredMember) and receiver.instance
                        and (receiver.producer in self.invalid_result_calls
                             or receiver.read and not receiver.read.valid)):
                    origins = (None,)
                if isinstance(receiver, MethodReference) and receiver.read:
                    read = receiver.read
                    if not read.valid or (not read.observed and not self._valid_method_reference(
                            read.reference)):
                        origins = (None,)
                        selection = None
            key = record.pop("_selection_key", None)
            record.pop("_selection_name", None)
            if invoked is None:
                if any(isinstance(v, MethodReference) and not self._valid_method_reference(v)
                       for v in receivers):
                    origins = (None,)
                if key and key.capture and not self._stable_module_binding(key):
                    selection = None
                if selection and any(self._receiver_capture(v) for v in receivers):
                    member, _ = selection
                    if self._member_was_changed(ClassValue(member.class_key), member.name):
                        selection = None
            selectors = self._member_receiver_dependencies(receivers, patches)
            if selectors is None:
                continue
            paths = []
            invalid = False
            for origin in origins:
                if not isinstance(origin, ImportedBase):
                    paths.append(origin)
                    continue
                if not self._valid_inheritance_origin(origin, method, patches):
                    invalid = True
                    paths.append(None)
                    continue
                if origin.read and origin.read.observed:
                    paths.extend(self._observed_paths(origin, method))
                else:
                    paths.append(origin.path)
            if (not invalid or any(path is not None for path in paths)
                    or "super_base_path" in record
                    or any(isinstance(v, ImportedBase) and v.parent_reads for v in origins)):
                record["function_local_member"] = tuple(dict.fromkeys(paths)), method
                if selectors:
                    record["member_lookup_paths"] = selectors
                if selection is not None:
                    member, expected = selection
                    field = member.origin
                    if (paths == [expected]
                            and self._valid_inheritance_origin(field, "__new__", patches)
                            and (not field.read or not field.read.observed
                                 or self._observed_paths(field, "__new__") == (field.path,))):
                        record["member_result"] = expected + "." + method
        for position, value in self._member_assignments.items():
            if value.instance and (value.producer in self.invalid_result_calls
                                   or value.read and not value.read.valid):
                self.invoked_aliases[position] = (None,)
                continue
            if value.result_owner:
                self.member_results[position] = value.result_owner, False, (value.origin.path,)
                continue
            if value.instance and value.origin.read and value.origin.read.observed:
                self.invoked_aliases[position] = self._observed_paths(value.origin, "__call__")
                continue
            selectors = self._member_receiver_dependencies((value,), patches)
            if (selectors is not None
                    and self._valid_inheritance_origin(value.origin, "__new__", patches)):
                self.member_results[position] = value.origin.path, not value.typed, selectors
            elif value.lookup_index >= 0:
                # A rejected selection cannot establish a local owner for the assigned symbol.
                self.invoked_aliases[position] = (None,)
        # Only the visitor uses live inheritance values. Keeping them on module
        # bindings would copy closure reads and patch histories into every cache clone.
        for binding in self.module_scope.bindings.values():
            binding.inheritance_values = None
        self._member_assignments.clear()
        self._pending_member_calls.clear()
        self._inheritance_deferred.clear()
        self._inheritance_guard_scopes.clear()
        self._inheritance_expressions.clear()
        self._inheritance_elements.clear()
        self._inheritance_classes.clear()
        self._instance_fields.clear()
        self._field_producers.clear()
        self._inheritance_writes.clear()

    ## Evaluate defaults in order before moving on to parameter annotations.
    ## 按顺序计算默认参数，再处理参数注解。
    #
    #  @param args Function or lambda parameter list.
    #  @return Tracked identities captured at each default expression.
    def _visit_inheritance_parameters(self, args):
        positional = args.posonlyargs + args.args
        defaults = list(zip(positional[len(positional) - len(args.defaults):], args.defaults))
        defaults.extend(zip(args.kwonlyargs, args.kw_defaults))
        captured = {}
        for arg, expr in defaults:
            if expr is not None:
                self.visit(expr)
                values = self._inheritance_values(expr)
                if values:
                    captured[arg.arg] = values
        for arg in (*positional, args.vararg, *args.kwonlyargs, args.kwarg):
            if arg is not None:
                self.visit(arg)
        return captured

    ## Visit a deferred function's header in the enclosing evaluation scope.
    ## 在外围求值作用域访问延迟执行函数的声明头。
    #
    #  @param node Source function definition.
    #  @return Default parameter identities and call group boundaries for output.
    def _visit_inheritance_function_header(self, node):
        decorators = len(self.api_calls)
        for decorator in node.decorator_list:
            self.visit(decorator)
        arguments = len(self.api_calls)
        captured = self._visit_inheritance_parameters(node.args)
        annotations = len(self.api_calls)
        if node.returns is not None:
            self.visit(node.returns)
        for parameter in getattr(node, "type_params", ()):
            self.visit(parameter)
        return captured, (decorators, arguments, annotations, len(self.api_calls))

    ## Record explicit global or nonlocal writes for an observed closure.
    ## 为可见闭包记录显式 global 或 nonlocal 写入。
    #
    #  @param name Destination of the lexical write.
    #  @return None.
    def _record_inheritance_rebind(self, name):
        if not self._inheritance_bodies:
            return
        rebinds = self._inheritance_bodies[-1].rebinds
        lexical = self._inheritance_lexical.get(id(self.current_scope()))
        if lexical is None:
            return
        if name in lexical.globals:
            self._inheritance_module_rebinds.add(name)
            rebinds.add((id(self.module_scope), name))
        elif name in lexical.nonlocals:
            for scope in reversed(self.scope_stack[:-1]):
                if scope.kind == SCOPE_FUNCTION and (
                        name in scope.bindings
                        or name in self._mapping_local_names.get(id(scope), ())):
                    rebinds.add((id(scope), name))
                    break

    ## Isolate deferred writes and mark defaults as conditional on argument binding.
    ## 隔离延迟写入并标记依赖实参绑定的默认值。
    #
    #  @param node Function or lambda.
    #  @param defaults Definition-time default identities.
    #  @return None.
    def _enter_inheritance_body(self, node, defaults):
        args = node.args.posonlyargs + node.args.args
        scope = self.current_scope()
        self._inheritance_bodies.append(
            _Body(scope, self._inheritance_writes, tuple(arg.arg for arg in args),
                  tuple(defaults.items()), saved_fields=self._instance_fields))
        self._instance_fields = {}
        self._inheritance_writes = self._inheritance_writes.copy()
        for name, values in defaults.items():
            self._set_inheritance_values(name, self._captured_receivers(values, scope, name))

    ## Summarize deferred reads and writes and restore the enclosing write state.
    ## 汇总延迟读写并恢复外围写入状态。
    #
    #  @return Observed closure effects or None for an independent body.
    def _leave_inheritance_body(self):
        body = self._inheritance_bodies.pop()
        self._instance_fields = body.saved_fields
        writes = frozenset((owner, name)
                           for owner, name in self._inheritance_writes - body.saved_writes
                           if not isinstance(owner, ClassValue) or not owner.capture)
        self._inheritance_writes = body.saved_writes
        if writes or body.rebinds or body.captures or body.reads or body.inputs or body.returns:
            return ClosureEffects(writes, frozenset(body.rebinds), frozenset(body.captures),
                                  tuple(body.reads), id(body.scope), body.positional,
                                  body.defaults, tuple(body.inputs.items()), tuple(body.returns))
        return None

    ## Invalidate names written or deleted by unsupported assignments.
    ## 使不支持的赋值写入或删除的名称失效。
    #
    #  @param target Assignment or delete target.
    #  @return None.
    def _invalidate_inheritance_target(self, target):
        if isinstance(target, ast.Name):
            self._record_inheritance_rebind(target.id)
            self._set_inheritance_values(target.id, (None,))
        elif isinstance(target, (ast.List, ast.Tuple)):
            for item in target.elts:
                self._invalidate_inheritance_target(item)
        elif isinstance(target, ast.Starred):
            self._invalidate_inheritance_target(target.value)

    ## Bind a named expression using the evaluated RHS and its lexical source.
    ## 按已求值的右值和词法来源绑定海象表达式。
    #
    #  @param node Assignment expression.
    #  @param source RHS provenance computed before the write.
    #  @return None.
    def _bind_named_expression(self, node, source):
        scope = next(scope for scope in reversed(self.scope_stack)
                     if scope.kind in (SCOPE_CLASS, SCOPE_FUNCTION, SCOPE_MODULE))
        name = node.target.id
        values, _ = self._inheritance_assignment_value(node.value)
        if self._result_call_guards:
            self._remember_result_alias(node.target, values)
        self._inheritance_expressions[node] = values
        if scope is self.current_scope():
            self._bind_target_name(name, source, node.target)
        elif name not in scope.bindings:
            self._note_inheritance_binding(scope, name)
            self._assignment_counter += 1
            scope.bind(name, source, node.lineno, node.col_offset, self._assignment_counter)
        self._set_inheritance_values(name, values or (None,), scope)

    ## Resolve the possible item owner from an explicit short iterable.
    ## 从显式短序列中解析可能的元素身份。
    #
    #  @param node Iterable expression before entering a loop.
    #  @return Item candidates, or no evidence.
    def _inheritance_loop_items(self, node):
        if not isinstance(node, (ast.List, ast.Tuple, ast.Set)) or not node.elts:
            return ()
        elements = self._inheritance_elements.get(node, ())
        return merge_values(*(values for values, _ in elements)) if elements else ()
