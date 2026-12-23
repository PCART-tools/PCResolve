## @package pcresolve.ownership.collect.deferred_imports
#  Resolve import reads at known invocation points in the ownership visitor.
#  在归属访问器中按已知调用位置解析延迟读取的导入。

import ast
from dataclasses import replace

from pcresolve.ownership.collect.local_class_facts import (
    BuiltinValue, GuardedResult, ImportedBase, ImportRead, InheritedAttribute, _attribute_root,
    _may_be_patched, merge_values,
)
from pcresolve.ownership.scope import SCOPE_CLASS, SCOPE_MODULE
from pcresolve.ownership.sources import CallResult, ContainerItem, UnknownSource


## Record reads alongside closure effects and keep only resolved paths for project queries.
## 与闭包副作用一起记录读取，只为项目查询保留解析后的路径。
class DeferredImportMixin:
    ## Capture the lexical spelling being read, including aliases of imported attributes.
    ## 捕获实际读取的词法名称，包括导入属性的别名。
    #
    #  @param expr Name or attribute expression.
    #  @param origin Imported value visible when visiting the body.
    #  @param local Track patch timing even for a local import.
    #  @return Import with an optional deferred read.
    def _defer_import(self, expr, origin, local=False):
        if not self._inheritance_bodies:
            return origin
        root = _attribute_root(expr)
        if not isinstance(root, ast.Name):
            return origin
        name = root.id
        binding, scope = self._inheritance_binding(name)
        if binding is None:
            name = origin.name
            binding, scope = self._inheritance_binding(name)
        if binding is None or scope.kind == SCOPE_CLASS:
            return origin
        body = self._inheritance_bodies[-1]
        if scope is body.scope:
            if origin.read or not local:
                return origin
            # A local import executes in the body. Only earlier patches can affect it.
            read = ImportRead(0, "", origin.path)
        else:
            roots = self._inheritance_binding_values(name, binding, scope)
            if len(roots) != 1 or not isinstance(roots[0], ImportedBase):
                return origin
            read = ImportRead(id(scope), name, roots[0].path)
            self._inheritance_guard_scopes[id(scope)] = scope
        read.patches = frozenset(self._inheritance_import_patches())
        body.reads.append(read)
        return replace(origin, read=read)

    ## Observe the live binding, forwarding free reads through intermediate callers.
    ## 观察调用处有效绑定，跨中间调用者转发自由变量读取。
    #
    #  @param read Deferred root shared by consumers of this expression.
    #  @param bindings Lexical lookup at the current invocation.
    #  @return None.
    def _observe_import(self, read, bindings):
        patches = read.patches | frozenset(self._inheritance_import_patches())
        if self._inheritance_bodies:
            caller = self._inheritance_bodies[-1]
            if read.scope_id != id(caller.scope):
                caller.forward_import(replace(read, patches=patches))
                return
        if read.scope_id:
            values = bindings(read.scope_id, read.name)
            paths = []
            for value in values or (None,):
                if not isinstance(value, ImportedBase):
                    paths.append(None)
                elif value.read and self._inheritance_bodies:
                    # A local alias may itself have captured a still-deferred outer import.
                    parent = value.read
                    suffix = value.path[len(parent.root):] + read.suffix
                    caller.forward_import(replace(
                        read, scope_id=parent.scope_id, name=parent.name,
                        suffix=suffix, patches=patches | parent.patches))
                else:
                    paths.append(value.path + read.suffix)
            if not paths:
                return
        else:
            paths = (read.root,)
        observed = tuple((path, patches) for path in paths)
        read.observed[:] = merge_values((*read.observed, *observed))

    ## Rebuild the complete import path for each invocation and check member writes.
    ## 为每次调用重建完整导入路径并检查成员写入。
    #
    #  @param origin Imported expression with a deferred root.
    #  @param member Attribute selected at this site.
    #  @return Distinct paths, including None for unproven bindings.
    def _observed_paths(self, origin, member):
        read = origin.read
        suffix = origin.path[len(read.root):]
        paths = []
        for observation in read.observed:
            if not observation or not observation[0]:
                paths.append(None)
                continue
            root, patches = observation
            path = root + suffix
            if not suffix and read.scope_id:
                # A previously bound callable survives replacement on its former parent.
                patches = frozenset(p for p in patches if p[0] == root)
            if member == "__call__":
                # Passing an extracted callable as an argument cannot rebind its parent slot.
                patches = patches - {(path, None)}
            paths.append(None if _may_be_patched(path, member, patches) else path)
        return tuple(dict.fromkeys(paths))

    ## Retain guarded producers for exact literal slots in evaluation order.
    ## 按求值顺序为字面量容器的确定位置保留生产调用。
    #
    #  @param node Container visited by the ownership collector.
    #  @param elements Values captured as the collector visited each element.
    #  @return None.
    def _guard_container_items(self, node, elements):
        if isinstance(node, ast.Dict):
            if not all(isinstance(k, ast.Constant) for k in node.keys):
                return
            entries = zip((k.value for k in node.keys), elements[1::2])
        elif isinstance(node, (ast.List, ast.Tuple)):
            if any(isinstance(e, ast.Starred) for e in node.elts):
                return
            entries = enumerate(elements)
        else:
            return
        items = {}
        for key, (values, _) in entries:
            guards = tuple(v for v in values if isinstance(v, GuardedResult))
            if guards:
                items[key] = guards
                if not isinstance(node, ast.Dict):
                    items[key - len(elements)] = guards
            else:
                items.pop(key, None)
        if items:
            kind = self._inheritance_values(node)[0].kind
            self._inheritance_expressions[node] = (BuiltinValue(kind, tuple(items.items())),)

    ## Link argument dependencies and specialize returned parameters for this call only.
    ## 关联实参与形参的证据，并按当前调用替换返回值中的形参。
    #
    #  @param node Local call expression.
    #  @param callee Lexical function summary.
    #  @param actuals Evaluated arguments keyed by formal name.
    #  @return None.
    def _link_result_guards(self, node, callee, actuals):
        inputs = {}
        for name, param in callee.inputs:
            values = tuple(v for v in actuals.get(name, ()) if isinstance(v, GuardedResult))
            inputs[param] = values
            for v in values:
                self._result_links.setdefault(v.position, set()).add(param.position)
        result = tuple(dict.fromkeys(
            value for origin in callee.returns for value in inputs.get(origin, (origin,))))
        if result:
            self._inheritance_expressions[node] = result

    ## Keep the producer when a receiver, indexed item or chained result becomes a bare owner.
    ## 接收者、索引元素或链式结果简化为归属名称后，仍保留其生产调用。
    #
    #  @param expr Evaluated expression or receiver of a pending call.
    #  @return Contract dependencies carried by the receiver, excluding arguments.
    def _result_origins(self, expr):
        while isinstance(expr, (ast.Attribute, ast.Subscript, ast.Call, ast.NamedExpr)):
            if isinstance(expr, ast.Call):
                returned = self._inheritance_expressions.get(expr)
                if returned:
                    return tuple(v for v in returned if isinstance(v, GuardedResult))
                position = expr.lineno, expr.col_offset
                if self._inheritance_bodies and position not in self._result_call_guards:
                    # A literal item or argument can be read before assignment tracing.
                    self._result_import_path(expr)
                if position in self._result_call_guards:
                    return (GuardedResult(position),)
                expr = expr.func
            elif isinstance(expr, ast.Subscript):
                key = self._get_slice(expr.slice)
                guards = tuple(
                    guard for container in self._inheritance_values(expr.value)
                    if isinstance(container, BuiltinValue)
                    for index, values in container.guarded_items if index == key
                    for guard in values)
                if guards:
                    return guards
                expr = expr.value
            else:
                expr = expr.value
        if isinstance(expr, ast.Name):
            binding, scope = self._inheritance_binding(expr.id)
            if binding and binding.inheritance_values:
                return tuple(v for v in binding.inheritance_values if isinstance(v, GuardedResult))
            if binding and binding.binding_kind == "parameter" and self._inheritance_bodies:
                body = self._inheritance_bodies[-1]
                if scope is body.scope:
                    param = body.inputs.get(expr.id)
                    if param is None:
                        param = GuardedResult(("parameter", self._binding_key(binding)))
                        body.inputs[expr.id] = param
                        key = binding.lineno, binding.col_offset, expr.id
                        self._result_aliases[key] = (param.position,)
                    return (param,)
        return ()

    ## Link a symbol record to the guarded results in its lexical binding.
    ## 将符号记录关联到词法绑定中需要验证的返回值。
    #
    #  @param target Assigned name at this source position.
    #  @param values Alternatives captured before the target is rebound.
    #  @return None.
    def _remember_result_alias(self, target, values):
        guards = tuple(v.position for v in values if isinstance(v, GuardedResult))
        if guards:
            self._result_aliases[target.lineno, target.col_offset, target.id] = guards

    ## Register the callable before argument evaluation can affect its binding.
    ## 在参数求值可能改变绑定前登记可调用对象。
    #
    #  @param node Call visited by the ordinary collector.
    #  @param location Mutable call metadata.
    #  @return None.
    def _defer_import_call(self, node, location):
        if not isinstance(node.func, (ast.Name, ast.Attribute)):
            return
        if not self._inheritance_bodies and not self._inheritance_classes:
            return
        position = node.lineno, node.col_offset
        if self._inheritance_bodies and isinstance(node.func, ast.Attribute):
            receiver = node.func.value
            if isinstance(receiver, ast.Call):
                if (receiver.lineno, receiver.col_offset) in self._import_calls:
                    location["import_receiver"] = self.trace_source(receiver)
                return
            if isinstance(receiver, ast.Subscript) and isinstance(receiver.value, ast.Call):
                location["import_receiver"] = self.trace_source(receiver)
                return
            chain = self._attribute_chain_list(node.func)
            if chain:
                binding, _ = self._inheritance_binding(chain[0])
                if binding and isinstance(binding.source, (CallResult, ContainerItem)):
                    location["import_receiver"] = binding.source
                    location["import_suffix"] = "." + ".".join(chain[1:])
                    return
        values = self._inheritance_values(node.func)
        if len(values) != 1 or not isinstance(values[0], ImportedBase):
            return
        origin = self._defer_import(
            node.func, values[0], local=position in self._result_call_guards)
        if self._inheritance_classes:
            self._field_producers[position] = node, origin
        if origin.read:
            if origin.read is values[0].read and _may_be_patched(
                    origin.path, "__call__", self._inheritance_import_patches()):
                origin.read.saved_before_patch = True
            location["import_callee"] = True
            self._import_calls[position] = origin

    ## Save the read that supplied an alias, independent of later assignments to its root.
    ## 保存别名的来源读取，避免根名称的后续赋值改变已取得的值。
    #
    #  @param target Bound name.
    #  @param value Value at assignment.
    #  @return None.
    def _remember_import_alias(self, target, value):
        position = target.lineno, target.col_offset, target.id
        if isinstance(value, ImportedBase):
            if value.read or self.current_scope().kind == SCOPE_MODULE:
                self._import_alias_reads[position] = value, ""
        elif isinstance(value, InheritedAttribute) and len(value.callable_origins) == 1:
            base = value.callable_origins[0]
            if isinstance(base, ImportedBase) and base.read:
                self._import_alias_reads[position] = base, value.name

    ## Keep ordinary import resolution for an unchanged binding and unchanged member.
    ## 绑定和成员均未变化时保留原有导入解析。
    #
    #  @param origin Imported expression.
    #  @param paths Observed paths.
    #  @return Whether declaration and invocation facts may disagree.
    def _import_changed(self, origin, paths):
        read = origin.read
        if paths != (origin.path,) or read.saved_before_patch:
            return True
        scope = self._inheritance_guard_scopes.get(read.scope_id)
        binding = scope.receiver_binding(read.name) if scope else None
        return binding is None or self._binding_key(binding) != origin.binding_key

    ## Freeze invocation evidence and validate result contracts without retaining scopes.
    ## 固化调用证据并校验结果契约，不保留作用域对象。
    #
    #  @return None.
    def _finish_import_reads(self):
        for position, origin in self._import_calls.items():
            paths = self._observed_paths(origin, "__call__")
            if paths and self._import_changed(origin, paths):
                self.invoked_imports[position] = paths
        for position, (origin, member) in self._import_alias_reads.items():
            if not origin.read:
                binding = self.module_scope.receiver_binding(origin.name)
                if binding is None or self._binding_key(binding) != origin.binding_key:
                    self.invoked_aliases[position] = (origin.path,)
                continue
            paths = self._observed_paths(origin, member or "__call__")
            if paths and (member or self._import_changed(origin, paths)):
                self.invoked_aliases[position] = tuple(
                    path + "." + member if path and member else path for path in paths)
        invalid = set()
        for position, (origin, writes) in self._result_call_guards.items():
            paths = self.invoked_imports.get(position)
            if paths:
                if paths != (origin.path,):
                    invalid.add(position)
                continue
            captured = self._import_calls.get(position)
            if captured and captured.read.observed:
                continue
            if captured and captured.read.scope_id:
                read = captured.read
                scope = self._inheritance_guard_scopes[read.scope_id]
                values = self._inheritance_binding_values(
                    read.name, scope.receiver_binding(read.name), scope)
                uncertain = scope.kind == SCOPE_MODULE and (
                    self._inheritance_module_wildcard
                    or read.name in self._inheritance_module_rebinds)
                if (uncertain or len(values) != 1 or not isinstance(values[0], ImportedBase)
                        or values[0].path != read.root):
                    invalid.add(position)
            patches = [(owner, name) for group in writes for owner, name in group
                       if isinstance(owner, str)]
            if _may_be_patched(origin.path, "__call__", patches):
                invalid.add(position)
        self.invalid_result_calls = frozenset(invalid)
        # Parameter links can include recursion. Process each invalid dependency once.
        pending = list(invalid)
        while pending:
            for dependent in self._result_links.get(pending.pop(), ()):
                if dependent not in invalid:
                    invalid.add(dependent)
                    pending.append(dependent)
        self._result_links.clear()
        for record, producers in self._result_consumers:
            if not invalid.isdisjoint(producers):
                record.update(top="unknown", chain=["unknown"],
                              base=UnknownSource("invalidated result contract"),
                              function_local_resolved_func=record["func_name"])
                record.pop("import_receiver", None)
        self._result_consumers.clear()
        for position, producers in self._result_aliases.items():
            if not invalid.isdisjoint(producers):
                self.invoked_aliases[position] = (None,)
        self._result_aliases.clear()
        self._result_call_guards.clear()
        self._import_calls.clear()
        self._import_alias_reads.clear()
