## @package pcresolve.ownership.collect.local_class_facts
#  Collect function-local inheritance facts during the ownership visit.
#  在归属访问期间收集函数局部类继承事实。

import ast
from dataclasses import dataclass, field, replace

from pcresolve.ownership.builtin_ownership import _has_builtin_shape_method
from pcresolve.ownership.scope import SCOPE_CLASS, SCOPE_FUNCTION, SCOPE_MODULE


_LOOKUP_HOOKS = {"__bases__", "__getattribute__", "__getattr__"}
_CONSTRUCTION_HOOKS = {"__new__", "__init__", "__setattr__", *_LOOKUP_HOOKS}


## The imported path and lexical binding from which it came.
## 导入路径及其来源词法绑定。
@dataclass(frozen=True)
class ImportedBase:
    path: str
    scope_id: int
    name: str
    binding_key: int
    guarded: bool = False


## A class, its construction site, or the implicit receiver in a method body.
## 源码类、构造位置或方法体内的隐式接收者。
@dataclass(frozen=True)
class ClassValue:
    class_key: int
    construction: ast.AST = None
    capture: tuple = field(default=(), compare=False)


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


## Receiver writes and same-class calls observed in a local method body.
## 主访问器在局部类方法体内观察到的接收者写入和同类方法调用。
@dataclass
class MethodEffects:
    definition: ast.AST
    descriptor: str = ""
    binding_key: int = 0
    closure: ClosureEffects = None
    calls: set = field(default_factory=set)


## Members declared by one lexical class definition.
## 一个词法类定义声明的成员。
@dataclass
class ClassFacts:
    bases: tuple
    members: frozenset = frozenset()
    methods: dict = field(default_factory=dict)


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


## Recognize a named attribute changed by setattr or delattr.
## 识别 setattr 或 delattr 修改的属性。
#
#  @param node Call expression.
#  @return Receiver expression and member name, or None for a non-mutation.
def _attribute_mutation(node):
    func = node.func
    if isinstance(func, ast.Name) and func.id in ("setattr", "delattr") and len(node.args) >= 2:
        return node.args[0], _literal_name(node.args[1])
    if (isinstance(func, ast.Attribute) and func.attr in ("__setattr__", "__delattr__")
            and node.args):
        if isinstance(func.value, ast.Name) and func.value.id in ("object", "type"):
            if len(node.args) >= 2:
                return node.args[0], _literal_name(node.args[1])
        else:
            return func.value, _literal_name(node.args[0])
    return None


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
    ## Identify a function-local class from its enclosing scope's live binding.
    ## 根据外围作用域的当前绑定识别函数局部类。
    #
    #  @param scope Possible class scope.
    #  @return Class binding key, or None outside a supported class body.
    def _inheritance_class_key(self, scope):
        if scope is None or scope.kind != SCOPE_CLASS or scope.parent.kind != SCOPE_FUNCTION:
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
        cls.methods = {
            name: method for name, method in cls.methods.items()
            if name in bindings and method.binding_key == self._binding_key(bindings[name])
        }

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
            if parameter.arg not in self.current_scope().bindings:
                self._bind_target_name(parameter.arg, "local", parameter, "parameter")
            # Let the ordinary closure machinery substitute the invoked receiver.
            # 交给现有闭包逻辑，在调用时换入实际接收者。
            instance = node if method.descriptor == "instance" else None
            capture = (id(self.current_scope()), parameter.arg, instance)
            self._set_inheritance_values(parameter.arg, (ClassValue(key, instance, capture),))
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
            if name not in methods:
                continue
            # A later declaration can implement a helper called from __init__.
            # 构造器调用的辅助方法可能在类体后面才定义。
            if (not isinstance(receiver.construction, ast.Call)
                    and self._inheritance_class_key(self.current_scope().parent) == key):
                caller = methods.get(self.current_scope().name)
                if caller is not None:
                    caller.calls.add(name)
                    continue
            pending = [name]
            seen = set()
            while pending:
                target = pending.pop()
                if target in seen or target not in methods:
                    continue
                seen.add(target)
                method = methods[target]
                pending.extend(method.calls)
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
        self._inheritance_expressions = {}
        self._inheritance_elements = {}
        self._inheritance_writes = set()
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
            binding = scope.bindings.get(name)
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
        if (values and self._inheritance_bodies and scope.kind == SCOPE_FUNCTION
                and self._inheritance_bodies[-1].scope is not scope):
            return tuple(replace(value, capture=(id(scope), name, value.construction))
                         if isinstance(value, ClassValue) else value for value in values)
        return values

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
        if isinstance(node, (ast.Call, ast.NamedExpr, ast.IfExp, ast.Lambda)):
            return self._inheritance_expressions.get(node, ())
        kinds = {ast.Dict: "dict", ast.List: "list", ast.Set: "set", ast.Tuple: "tuple"}
        if type(node) in kinds:
            return (BuiltinValue(kinds[type(node)]),)
        return ()

    ## Extend an import path or resolve a supported member alias.
    ## 扩展导入路径或解析受支持的成员别名。
    #
    #  @param value Receiver candidate.
    #  @param name Attribute name.
    #  @return Converted identity or None.
    def _inheritance_attribute(self, value, name):
        if name == "__dict__" and isinstance(value, (ImportedBase, ClassValue)):
            return MemberNamespace(value)
        if isinstance(value, ImportedBase):
            return replace(value, path=value.path + "." + name)
        if name == "__class__" and isinstance(value, ClassValue) and value.construction:
            return ClassValue(value.class_key)
        return None

    ## Register a source class using the same binding later used at receiver lookup.
    ## 使用接收者查询将复用的同一绑定登记源码类。
    #
    #  @param binding Binding created for this class.
    #  @param bases Base values evaluated before binding the new class name.
    #  @return Class facts to populate during the main class visit.
    def _register_inheritance_class(self, binding, bases):
        key = self._binding_key(binding)
        guarded = []
        for base in bases:
            if isinstance(base, ImportedBase) and base.scope_id != id(self.current_scope()):
                for scope in self.scope_stack:
                    if id(scope) == base.scope_id:
                        self._inheritance_guard_scopes[id(scope)] = scope
                        break
                base = replace(base, guarded=True)
            guarded.append(base)
        self._inheritance_classes[key] = ClassFacts(tuple(guarded))
        binding.inheritance_values = (ClassValue(key),)
        return self._inheritance_classes[key]

    ## Identify builtin staticmethod and classmethod descriptors.
    ## 识别内置 staticmethod 与 classmethod 描述符。
    #
    #  @param node Decorator expression.
    #  @return Confirmed descriptor name or None for a shadowed or ambiguous name.
    def _native_inheritance_descriptor(self, node):
        names = ("staticmethod", "classmethod")
        root = _attribute_root(node)
        if not isinstance(root, ast.Name):
            return None
        binding, scope = self._inheritance_binding(root.id)
        if node is root and binding is None and scope is None:
            return root.id if root.id in names else None
        values = self._inheritance_values(node)
        for name in names:
            if values and all(isinstance(value, ImportedBase)
                              and value.path == "builtins." + name for value in values):
                return name
        return None

    ## Publish the identity of a constructor expression or a known builtin result.
    ## 发布构造表达式或已知内置结果的身份。
    #
    #  @param node Call expression.
    #  @param callees Target identities captured before visiting the arguments.
    #  @return None.
    def _inheritance_constructor(self, node, callees):
        values = []
        for callee in callees:
            value = None
            if isinstance(callee, ClassValue) and not callee.construction:
                cls = self._inheritance_classes[callee.class_key]
                changed = {name for owner, name in self._inheritance_writes if owner == callee}
                blockers = (None, "__new__", "__getattribute__", "__getattr__", "__setattr__")
                if cls.members.isdisjoint(blockers) and changed.isdisjoint(
                        {None} | _CONSTRUCTION_HOOKS):
                    value = ClassValue(callee.class_key, node, callee.capture)
                    self._apply_inheritance_method((value,), "__init__")
            values.append(value)
        if any(values):
            self._inheritance_expressions[node] = tuple(values)
        elif not callees and isinstance(node.func, ast.Name):
            name = node.func.id
            binding, _ = self._inheritance_binding(name)
            if binding is None and name in ("dict", "list", "set", "tuple", "str"):
                self._inheritance_expressions[node] = (BuiltinValue(name),)

    ## Capture literal elements as the main visitor evaluates them, before later rebindings.
    ## 在主访问器逐个求值字面量元素时记录身份，避免后续重绑污染先前元素。
    #
    #  @param node Literal container or starred argument.
    #  @return None.
    def _visit_inheritance_literal(self, node):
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
            self.visit(item)
            elements.append(self._inheritance_assignment_value(item))
        if any(values or children for values, children in elements):
            self._inheritance_elements[node] = tuple(elements)

    visit_List = visit_Tuple = visit_Set = visit_Dict = visit_Starred = _visit_inheritance_literal

    ## Capture assignment identity before any target is rebound.
    ## 在任何目标重新绑定前捕获赋值身份。
    #
    #  @param value Visited RHS expression.
    #  @return Direct values and captured positional elements, if present.
    def _inheritance_assignment_value(self, value):
        return self._inheritance_values(value), self._inheritance_elements.get(value, ())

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
            if isinstance(value, ast.Name) and values:
                for path in self._inheritance_paths:
                    if path.track_changes and path.scope is self.current_scope():
                        path.aliases[target.id] = path.aliases.get(value.id, value.id)
            if isinstance(value, (ast.List, ast.Tuple, ast.Dict, ast.Set)):
                self._inheritance_escape(value)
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
            binding = scope.bindings.get(capture[1])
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
    #  @return None.
    def _visit_inheritance_arguments(self, node, callees):
        self.visit(node.func)
        if isinstance(node.func, ast.Lambda):
            callees = self._inheritance_values(node.func)
        receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
        receivers = self._inheritance_values(receiver) if receiver is not None else ()
        mutation = _attribute_mutation(node)
        arguments = []
        for arg in node.args:
            self.visit(arg)
            arguments.append(self._inheritance_values(arg))
        keywords = []
        for keyword in node.keywords:
            self.visit(keyword)
            keywords.append(self._inheritance_values(keyword.value))
        if (isinstance(node.func, ast.Name) and node.func.id == "super"
                and self._inheritance_binding("super") == (None, None)):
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
        if callees and all(isinstance(callee, ClosureEffects) for callee in callees):
            return
        args = [*node.args, *(item.value for item in node.keywords)]
        for arg, values in zip(args, arguments + keywords):
            if values and arg not in self._inheritance_elements:
                self._write_inheritance_values(values, None)
            else:
                self._inheritance_escape(arg)

    ## Resolve a deferred member read using the binding at a direct invocation.
    ## 按直接调用时的绑定解析延迟的成员读取。
    #
    #  @param record Call inside the invoked body.
    #  @param bindings Lookup for live closure variables or supplied arguments.
    #  @return None.
    def _resolve_inheritance_read(self, record, bindings):
        original, method = record["function_local_member"]
        origins = []
        for receiver in record["_inheritance_receiver_values"]:
            if not isinstance(receiver, ClassValue) or not receiver.capture:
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
                    if isinstance(origin, ImportedBase) and origin.guarded:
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
        if None in original:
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
            return self._inheritance_binding_values(name, scope.bindings.get(name), scope)

        for index in callee.reads:
            record = self._inheritance_deferred[index]
            # A wrapper body cannot freeze a variable owned by an outer function.
            # 转调函数定义时，不能提前固定其外层函数的自由变量。
            if self._inheritance_bodies:
                caller = self._inheritance_bodies[-1]
                if any(isinstance(value, ClassValue) and value.capture
                       and value.capture[0] in scopes
                       and value.capture[0] not in (callee.scope_id, id(caller.scope))
                       for value in record["_inheritance_receiver_values"]):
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

    ## Resolve one callable member from a class or constructed instance.
    ## 根据类或构造实例解析一个可调用成员。
    #
    #  @param value Receiver alternative.
    #  @param method Called member name.
    #  @return Candidate paths, None for a blocker, or reserved local/Python markers.
    def _inheritance_member(self, value, method):
        if isinstance(value, BuiltinValue):
            return ("python",) if _has_builtin_shape_method(value.kind, method) else (None,)
        if not isinstance(value, ClassValue):
            return (None,)
        cls = self._inheritance_classes[value.class_key]
        class_value = ClassValue(value.class_key)
        if any((class_value, name) in self._inheritance_writes
               for name in {None, method} | _LOOKUP_HOOKS):
            return (None,)
        if value.construction and any((value, name) in self._inheritance_writes
                                      for name in (None, method, "__class__")):
            return (None,)
        if method in cls.methods:
            return ("",)
        if method in cls.members:
            return (None,)
        return tuple(base if isinstance(base, ImportedBase) and not _may_be_patched(
            base.path, method, self._inheritance_import_patches()) else None for base in cls.bases)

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
        if not self._inheritance_classes or not isinstance(node.func, ast.Attribute):
            return
        receiver = node.func.value
        if not isinstance(receiver, (ast.Name, ast.NamedExpr)):
            return
        values = self._inheritance_values(receiver)
        if not any(isinstance(value, ClassValue) and not isinstance(
                value.construction, (ast.FunctionDef, ast.AsyncFunctionDef)) for value in values):
            return
        method = node.func.attr
        origins = tuple(dict.fromkeys(
            path for value in values for path in self._inheritance_member(value, method)))
        location["function_local_member"] = origins, method
        location["_inheritance_receiver_values"] = values

    ## Remember a record for validation against final enclosing bindings.
    ## 记录调用以便用最终外围绑定验证。
    #
    #  @param record Completed ownership call record.
    #  @return None.
    def _defer_inheritance_member(self, record):
        evidence = record.get("function_local_member")
        if evidence is None:
            return
        captured = any(isinstance(value, ClassValue) and value.capture
                       for value in record["_inheritance_receiver_values"])
        guarded = any(isinstance(base, ImportedBase) and base.guarded
                      and self._inheritance_guard_scopes[base.scope_id].kind == SCOPE_FUNCTION
                      for base in evidence[0])
        if (captured or guarded) and self._inheritance_bodies:
            self._inheritance_bodies[-1].reads.append(len(self._inheritance_deferred))
        for path in self._inheritance_paths:
            if path.track_changes and path.scope is self.current_scope():
                name = record["func_name"].partition(".")[0]
                path.receivers[id(record)] = path.aliases.get(name, name)
        self._inheritance_deferred.append(record)

    ## Validate guarded imports and strip transient values from call records.
    ## 验证受保护的导入并移除调用记录中的临时值。
    #
    #  @return None.
    def _finish_inheritance(self):
        patches = self._inheritance_import_patches()
        for record in self._inheritance_deferred:
            origins, method = record.pop("function_local_member")
            origins = record.pop("_inheritance_invoked", origins)
            record.pop("_inheritance_receiver_values", None)
            paths = []
            invalid = False
            for origin in origins:
                if not isinstance(origin, ImportedBase):
                    paths.append(origin)
                    continue
                scope = (self._inheritance_guard_scopes.get(origin.scope_id)
                         if origin.guarded else None)
                if scope is not None:
                    binding = scope.bindings.get(origin.name)
                    if (binding is None or self._binding_key(binding) != origin.binding_key
                            or (binding.inheritance_values is not None and not any(
                                isinstance(value, ImportedBase)
                                and value.binding_key == origin.binding_key
                                for value in binding.inheritance_values))
                            or (scope.kind == SCOPE_MODULE and (
                                self._inheritance_module_wildcard
                                or origin.name in self._inheritance_module_rebinds
                                or _may_be_patched(origin.path, method, patches)))):
                        invalid = True
                        paths.append(None)
                        continue
                paths.append(origin.path)
            if not invalid or any(path is not None for path in paths):
                record["function_local_member"] = tuple(dict.fromkeys(paths)), method
        self._inheritance_deferred.clear()
        self._inheritance_guard_scopes.clear()
        self._inheritance_expressions.clear()
        self._inheritance_elements.clear()
        self._inheritance_classes.clear()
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
                  tuple(defaults.items())))
        self._inheritance_writes = self._inheritance_writes.copy()
        for name, values in defaults.items():
            guarded = tuple(replace(value, capture=(id(scope), name, value.construction))
                            if isinstance(value, ClassValue) else value for value in values)
            self._set_inheritance_values(name, guarded)

    ## Summarize deferred reads and writes and restore the enclosing write state.
    ## 汇总延迟读写并恢复外围写入状态。
    #
    #  @return Observed closure effects or None for an independent body.
    def _leave_inheritance_body(self):
        body = self._inheritance_bodies.pop()
        writes = frozenset((owner, name)
                           for owner, name in self._inheritance_writes - body.saved_writes
                           if not isinstance(owner, ClassValue) or not owner.capture)
        self._inheritance_writes = body.saved_writes
        if writes or body.rebinds or body.captures or body.reads:
            return ClosureEffects(writes, frozenset(body.rebinds), frozenset(body.captures),
                                  tuple(body.reads), id(body.scope), body.positional,
                                  body.defaults)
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
        values = self._inheritance_values(node.value)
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
