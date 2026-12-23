## @package pcresolve.ownership.collect.declared_members
#  Track declared members and inherited attributes using live class bindings.
#  使用当前类绑定追踪已声明成员和继承属性。

import ast
from dataclasses import replace

from pcresolve.ownership.collect.local_class_facts import (
    BuiltinValue, ClassValue, DeclaredMember, GuardedResult, ImportedBase, InheritedAttribute,
    MemberNamespace, MemberRead, ParentRead, SelectorKey, _LOOKUP_HOOKS, _literal_name,
    _attribute_root, _may_be_patched,
)
from pcresolve.ownership.ownership_contracts import (
    _match_result_item_owner, _match_result_owner, _result_tuple_fields,
)
from pcresolve.ownership.scope import SCOPE_FUNCTION
from pcresolve.ownership.sources import CallResult


## Bind a single selector argument by position or keyword.
## 按位置或关键字绑定单个选择参数。
#
#  @param node Call expression.
#  @param parameter Allowed keyword, None for an opaque signature.
#  @return Argument expression or None for an unsupported argument list.
def _selection_argument(node, parameter=None):
    if len(node.args) == 1 and not node.keywords:
        return node.args[0]
    if not node.args and len(node.keywords) == 1:
        keyword = node.keywords[0]
        if keyword.arg and (parameter is None or keyword.arg == parameter):
            return keyword.value
    return None


## Resolve direct declarations and proven selections during the ownership visit.
## 在归属访问期间解析直接声明和有依据的成员选择。
class DeclaredMemberMixin:
    ## Store an import-backed value on one ordinary, locally constructed object.
    ## 按构造位置记录普通本地实例中来自导入调用的属性值。
    #
    #  @param target Attribute store after the previous value was invalidated.
    #  @param expr Evaluated right-hand expression.
    #  @param values Lexical identities captured from that expression.
    #  @return Whether the store has a unique supported receiver and producer.
    def _bind_instance_field(self, target, expr, values):
        if not self._inheritance_classes or not isinstance(target.value, ast.Name):
            return False
        owners = self._inheritance_values(target.value)
        if len(owners) != 1 or not isinstance(owners[0], ClassValue):
            return False
        owner = owners[0]
        name = target.attr
        if not isinstance(owner.construction, ast.Call) or name.startswith("__"):
            return False
        for parent in self._class_lineage(owner.class_key):
            cls = self._inheritance_classes[parent.class_key]
            if (cls.bases or name in cls.members or "__slots__" in cls.members
                    or not cls.members.isdisjoint(_LOOKUP_HOOKS | {"__setattr__", "__new__"})):
                return False
        read = None
        if owner.capture and self._inheritance_bodies:
            read = MemberRead(replace(owner, construction=owner.capture[2]), name, "")
        if len(values) == 1 and isinstance(values[0], DeclaredMember) and values[0].instance:
            member = replace(values[0], instance=owner, class_key=owner.class_key, name=name)
        else:
            member = self._instance_field_source(owner, name, expr, values)
        if not member:
            return False
        if read:
            self._inheritance_bodies[-1].reads.append(read)
            member = replace(member, read=read)
        self._instance_fields[owner, name] = member
        return True

    ## Recover a field producer from the original call or its lexical alias.
    ## 通过原调用或其词法别名取得字段值来源。
    #
    #  @param owner Constructed local instance.
    #  @param name Field being assigned.
    #  @param expr Right-hand expression.
    #  @param values Captured lexical values for the expression.
    #  @return A field with its exact producer or None for an ambiguous source.
    def _instance_field_source(self, owner, name, expr, values):
        indexed = isinstance(expr, ast.Subscript)
        call = expr.value if indexed else expr
        item_owner = None
        if isinstance(call, ast.Call) and isinstance(_attribute_root(call.func), ast.Name):
            position = call.lineno, call.col_offset
        elif isinstance(expr, ast.Name):
            binding, scope = self._inheritance_binding(expr.id)
            if self._inheritance_bodies and scope is not self._inheritance_bodies[-1].scope:
                return None
            source = binding.source if binding else None
            if isinstance(source, CallResult):
                position = source.call_lineno, source.call_col_offset
            elif (isinstance(source, str) and len(values) == 1
                  and isinstance(values[0], GuardedResult)):
                position = values[0].position
                item_owner = source
                indexed = True
            else:
                return None
        else:
            return None
        producer = self._field_producers.get(position)
        if not producer:
            return None
        node, origin = producer
        path = origin.path
        if ("." not in path or path.startswith("builtins.") or path in self._shadowed_functions
                or _result_tuple_fields(path, True, self._tuple_layouts)
                or _may_be_patched(path, "__call__", self._inheritance_import_patches())):
            return None
        match = _match_result_item_owner if indexed else _match_result_owner
        result = match(None, None, path)
        if indexed and (not result or item_owner and item_owner != result):
            return None
        if result or origin.read:
            self._guard_result_import(node, origin)
        return DeclaredMember(
            owner.class_key, name, origin, True, instance=owner,
            result_owner=result or "", producer=position)

    ## Capture a declaration backed by the actual import at the assignment.
    ## 用赋值位置的真实导入绑定记录类成员声明。
    #
    #  @param node Assignment supplying the member.
    #  @return Declaration or None when the origin cannot be established.
    def _declared_member(self, node):
        if not isinstance(node.value, ast.Call):
            return None
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            return None
        scope = self.current_scope()
        key = self._inheritance_class_key(scope)
        if key not in self._inheritance_classes:
            return None
        origins = self._inheritance_values(node.value.func)
        if len(origins) != 1 or not isinstance(origins[0], ImportedBase):
            return None
        origin = origins[0]
        prefix, _, called = origin.path.rpartition(".")
        if (not prefix or prefix == "builtins"
                or _match_result_owner(prefix, called, origin.path)
                or _result_tuple_fields(origin.path, True, self._tuple_layouts)
                or _may_be_patched(origin.path, "__new__", self._inheritance_import_patches())):
            return None
        # A call alone cannot distinguish a constructor from an arbitrary factory.
        # 仅凭调用无法区分构造器和任意工厂，类型须由同一导入的注解或基类印证。
        annotation = getattr(node, "annotation", None)
        cls = self._inheritance_classes[key]
        typed = (self._inheritance_values(annotation) == origins
                 or (len(cls.bases) == 1 and isinstance(cls.bases[0], ImportedBase)
                     and replace(cls.bases[0], guarded=False) == origin))
        if scope.parent.kind == SCOPE_FUNCTION and origin.scope_id != id(scope.parent):
            for outer in self.scope_stack:
                if id(outer) == origin.scope_id and outer is not scope:
                    self._inheritance_guard_scopes[id(outer)] = outer
                    origin = replace(origin, guarded=True)
                    break
        declaration = node.value if annotation is None or typed else None
        return DeclaredMember(key, targets[0].id, origin, typed, declaration=declaration)

    ## Confirm a selection only when its annotation independently names the same import.
    ## 只有类型注解独立指向同一导入来源时，才确认所选成员的归属。
    #
    #  @param values Possible selected members.
    #  @param annotation Type identities captured in the annotation's lexical scope.
    #  @return Refined identities or the original alternatives.
    def _annotated_members(self, values, annotation):
        if (len(values) != 1 or not isinstance(values[0], DeclaredMember)
                or len(annotation) != 1 or not isinstance(annotation[0], ImportedBase)):
            return values
        member = values[0]
        if (member.origin.path != annotation[0].path
                or _may_be_patched(member.origin.path, "__new__",
                                   self._inheritance_import_patches())):
            return (replace(member, typed=False),)
        return (replace(member, typed=True),)

    ## Distinguish a surviving declaration from an unshadowed inherited attribute.
    ## 区分仍然有效的成员声明和未被遮蔽的继承属性。
    #
    #  @param value Class or instance.
    #  @param name Requested attribute.
    #  @param accessor Local method used for the read, when applicable.
    #  @return Attribute identity or None when lookup is unsafe.
    def _class_attribute_value(self, value, name, accessor=""):
        cls = self._inheritance_classes[value.class_key]
        if (not name or name.startswith("__") or not cls.members.isdisjoint(_LOOKUP_HOOKS)
                or self._member_was_changed(value, name)):
            return None
        if name in cls.declarations:
            member = cls.declarations[name]
            if value.capture and self._inheritance_bodies:
                read = MemberRead(value, name, accessor)
                self._inheritance_bodies[-1].reads.append(read)
                member = replace(member, read=read)
            return member
        if name not in cls.members and len(cls.bases) == 1 and isinstance(
                cls.bases[0], ImportedBase):
            return InheritedAttribute(
                value, name, callable_origins=self._external_member_paths(cls, name))
        return None

    ## Select a literal key of a class namespace, excluding instance dictionaries.
    ## 选取类命名空间的字面量键，排除实例字典。
    #
    #  @param values Namespace alternatives.
    #  @param name Literal key.
    #  @return Declared members or missing evidence.
    def _namespace_members(self, values, name):
        selected = []
        for value in values:
            owner = value.owner if isinstance(value, MemberNamespace) else None
            member = None
            if isinstance(owner, ClassValue) and owner.construction is None:
                member = self._class_attribute_value(owner, name)
            selected.append(member if isinstance(member, DeclaredMember) else None)
        return tuple(selected) if any(selected) else ()

    ## Describe a synchronous accessor with a single explicit return expression.
    ## 为仅有一条显式返回语句的同步访问方法记录成员选择方式。
    #
    #  @param node Method definition.
    #  @param method Descriptor and dependencies of the accessor.
    #  @param args Positional parameters including the receiver.
    #  @return Fixed name and optional key parameter, or empty for an opaque return.
    def _member_selector(self, node, method, args):
        params = node.args
        if (not isinstance(node, ast.FunctionDef) or len(node.body) != 1
                or not isinstance(node.body[0], ast.Return) or len(args) > 2
                or params.vararg or params.kwarg or params.kwonlyargs or params.defaults):
            return ()
        expr = node.body[0].value
        if isinstance(expr, ast.Attribute) and len(args) == 1:
            if isinstance(expr.value, ast.Name) and expr.value.id == args[0].arg:
                return (expr.attr, None)
            return ()
        if (isinstance(expr, ast.Call) and self._native_callable_name(expr.func) == "getattr"
                and len(expr.args) == 2 and not expr.keywords):
            self._guard_selector_builtin(method, expr.func)
            receiver, key = expr.args
        elif isinstance(expr, ast.Subscript) and method.descriptor == "classmethod":
            namespace = expr.value
            if isinstance(namespace, ast.Attribute) and namespace.attr == "__dict__":
                receiver = namespace.value
            elif (isinstance(namespace, ast.Call) and len(namespace.args) == 1
                  and not namespace.keywords and self._native_callable_name(namespace.func)
                  == "vars"):
                self._guard_selector_builtin(method, namespace.func)
                receiver = namespace.args[0]
            else:
                return ()
            key = expr.slice
        else:
            return ()
        if not isinstance(receiver, ast.Name) or receiver.id != args[0].arg:
            return ()
        if len(args) == 1 and _literal_name(key):
            return (_literal_name(key), None)
        if len(args) == 2 and isinstance(key, ast.Name) and key.id == args[1].arg:
            return (None, args[1].arg if args[1] in params.args else "")
        return ()

    ## Remember the defining scope of a builtin referenced by an accessor.
    ## 记录访问方法所使用内置名称的定义作用域。
    #
    #  @param method Accessor summary.
    #  @param func Builtin expression in the return statement.
    #  @return None.
    def _guard_selector_builtin(self, method, func):
        while isinstance(func, ast.Attribute):
            func = func.value
        if isinstance(func, ast.Name):
            binding, scope = self._inheritance_binding(func.id)
            method.selector_guard = (scope or self.module_scope, func.id, binding)

    ## Check the method binding and its builtin dependency at invocation.
    ## 调用时验证方法绑定及其依赖的内置名称。
    #
    #  @param receiver Invoked receiver.
    #  @param name Accessor name.
    #  @return Valid method summary or None.
    def _live_accessor(self, receiver, name):
        method = self._inheritance_classes[receiver.class_key].methods.get(name)
        if (not method or not method.selector or self._member_was_changed(receiver, name)
                or (method.descriptor == "instance" and not receiver.construction)):
            return None
        if method.selector_guard:
            scope, root, binding = method.selector_guard
            if scope.bindings.get(root) is not binding:
                return None
        return method

    ## Validate a captured parent or member when the enclosing function runs.
    ## 在外围函数执行位置检查捕获的父类或成员绑定。
    #
    #  @param read Parent binding or class attribute read.
    #  @param callee Closure summary being applied.
    #  @param scopes Active lexical scopes.
    #  @param bindings Binding lookup with actual parameters substituted.
    #  @return None.
    def _check_member_read(self, read, callee, scopes, bindings):
        receiver = read.receiver
        scope_id, name, construction = receiver.capture
        if self._inheritance_bodies:
            caller = self._inheritance_bodies[-1]
            if scope_id in scopes and scope_id not in (callee.scope_id, id(caller.scope)):
                caller.reads.append(read)
                return
        expected = ClassValue(receiver.class_key, construction)
        if isinstance(read, ParentRead):
            if bindings(scope_id, name) != (expected,):
                read.changed.add(None)
            lineage = set(self._class_lineage(receiver.class_key))
            read.changed.update(member for owner, member in self._inheritance_writes
                                if owner in lineage)
            return
        if (bindings(scope_id, name) != (expected,)
                or self._member_was_changed(receiver, read.name)
                or (read.accessor and not self._live_accessor(receiver, read.accessor))):
            read.valid = False

    ## Resolve a local accessor only while the exact method binding survives.
    ## 仅在对应方法绑定仍然有效时解析本地访问方法。
    #
    #  @param node Invoked method.
    #  @param receiver Bound receiver.
    #  @return Literal member name or None.
    def _accessor_member(self, node, receiver):
        method = self._live_accessor(receiver, node.func.attr)
        if method is None:
            return None
        fixed, parameter = method.selector
        if fixed:
            return fixed if not node.args and not node.keywords else None
        return _literal_name(_selection_argument(node, parameter))

    ## Publish a member read for a builtin selector or a verified local accessor.
    ## 记录通过内置操作或已验证的本地方法读取的成员。
    #
    #  @param node Call expression.
    #  @param native Builtin callable identity, if established.
    #  @param receivers Possible method receivers.
    #  @param arguments Positional argument identities.
    #  @return None.
    def _capture_member_expression(self, node, native, receivers, arguments):
        accessor = ""
        if native == "vars" and len(arguments) == 1 and not node.keywords:
            values = tuple(MemberNamespace(v) if isinstance(v, ClassValue) else None
                           for v in arguments[0])
            if any(values):
                self._inheritance_expressions[node] = values
            return
        if native == "getattr" and len(arguments) == 2 and not node.keywords:
            receivers = arguments[0]
            name = _literal_name(node.args[1])
        elif len(receivers) == 1 and isinstance(receivers[0], ClassValue):
            accessor = node.func.attr
            name = self._accessor_member(node, receivers[0])
        else:
            return
        if name and len(receivers) == 1 and isinstance(receivers[0], ClassValue):
            member = self._class_attribute_value(receivers[0], name, accessor)
            if isinstance(member, DeclaredMember):
                values = (member,)
                if accessor:
                    method = self._inheritance_classes[receivers[0].class_key].methods[accessor]
                    if method.return_type:
                        values = self._annotated_members(values, method.return_type)
                self._inheritance_expressions[node] = values

    ## Confirm a selector against both imported paths and the declaration arguments.
    ## 根据两个完整导入路径和声明参数确认选择方法的返回对象。
    #
    #  @param node External call.
    #  @param attribute Inherited receiver.
    #  @param origins Candidate callable origins.
    #  @param method Attribute name captured before any callable aliasing.
    #  @param location Call record metadata.
    #  @return None.
    def _capture_member_candidate(self, node, attribute, origins, method, location):
        if len(origins) != 1 or not isinstance(origins[0], ImportedBase):
            return
        argument = _selection_argument(node)
        if not isinstance(argument, (ast.Name, ast.Constant)):
            return
        keys = self._inheritance_values(argument)
        if len(keys) != 1 or not isinstance(keys[0], SelectorKey):
            return
        member = self._class_attribute_value(attribute.receiver, keys[0].name)
        if not isinstance(member, DeclaredMember):
            return
        selector = origins[0].path + "." + method
        constructor = member.origin.path
        lookup = self._member_lookups.get((selector, constructor))
        declaration = member.declaration
        verified = (
            lookup is not None and declaration is not None
            and _selection_argument(node, lookup.parameter) is argument
            and len(declaration.args) <= lookup.max_positional
            and not any(isinstance(arg, ast.Starred) for arg in declaration.args)
            and not any(kw.arg in (None, lookup.rename_keyword) for kw in declaration.keywords)
        )
        if verified or constructor.partition(".")[0] == selector.partition(".")[0]:
            # Reuse the constructor read only for the selected return object.
            # A type on the declaration alone cannot type an opaque return.
            origin = member.origin
            if declaration is not None:
                captured = self._import_calls.get((declaration.lineno, declaration.col_offset))
                if captured is not None:
                    origin = replace(origin, read=captured.read)
            selected = replace(member, origin=origin, typed=verified)
            location["_member_selection"] = node, selected, origins[0].path
            if isinstance(argument, ast.Name):
                location["_selection_key"] = keys[0]
                location["_selection_name"] = argument.id

    ## Check a selected member independently of the callable used to select it.
    ## 分别验证所选成员及选取它的调用。
    #
    #  @param value Inherited attribute or declared member.
    #  @param method Requested method.
    #  @return Candidate origins including a blocker for unproven results.
    def _member_origins(self, value, method):
        if isinstance(value, DeclaredMember):
            shared = replace(value, typed=False, lookup_index=-1, read=None)
            origin = value.origin
        else:
            shared = InheritedAttribute(ClassValue(value.receiver.class_key), value.name)
            # A saved namespace survives replacement of the original class attribute.
            bases = (value.callable_origins if value.capture
                     else self._inheritance_member(value.receiver, value.name))
            if len(bases) != 1 or not isinstance(bases[0], ImportedBase):
                return (None,)
            origin = replace(bases[0], path=bases[0].path + "." + value.name)
        if (any((shared, name) in self._inheritance_writes
                for name in (None, method, "__class__", "__getattribute__"))
                or _may_be_patched(origin.path, method, self._inheritance_import_patches())):
            return (None,)
        if isinstance(value, DeclaredMember):
            if value.result_owner:
                return (value.result_owner,)
            if not value.typed:
                return (origin, None)
        return (origin,)

    ## Recheck a free receiver or default parameter at invocation.
    ## 在调用时重新检查自由变量或默认实参。
    #
    #  @param value Attribute or declared member.
    #  @param bindings Lookup in live lexical scopes.
    #  @return Live identity, builtin evidence or a blocker.
    def _live_member_receiver(self, value, bindings):
        capture = self._receiver_capture(value)
        if not capture:
            return (value,)
        if isinstance(value, DeclaredMember) and value.read and not value.capture:
            return (value,) if value.read.valid else (None,)
        scope_id, name, construction = capture
        live = bindings(scope_id, name)
        if (isinstance(value, DeclaredMember) and live
                and all(isinstance(v, BuiltinValue) for v in live)):
            return live
        expected = value if value.capture else ClassValue(value.receiver.class_key, construction)
        return (value,) if live == (expected,) else (None,)

    ## Validate receivers and retain selector paths for project-level shadow checks.
    ## 验证接收者并保留选择方法路径，供项目级遮蔽检查使用。
    #
    #  @param receivers Recorded receiver alternatives.
    #  @param patches Visible module-level writes.
    #  @return Selector paths, or None if any receiver is invalid.
    def _member_receiver_dependencies(self, receivers, patches):
        selectors = ()
        for value in receivers:
            if isinstance(value, InheritedAttribute):
                base = self._inheritance_classes[value.receiver.class_key].bases[0]
                if not self._valid_inheritance_origin(base, value.name, patches):
                    return None
            elif isinstance(value, DeclaredMember):
                if value.result_owner:
                    selectors += (value.origin.path,)
                if not value.instance and value.read and not value.read.valid:
                    return None
                if value.lookup_index < 0:
                    continue
                lookup = self._inheritance_deferred[value.lookup_index]
                selector = lookup.get("member_result")
                if not selector:
                    return None
                selectors += (selector,)
        return selectors
