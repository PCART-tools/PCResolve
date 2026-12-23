## @package pcresolve.ownership.collect.local_class_flow
#  Merge changes to inheritance evidence within ownership control-flow visits.
#  在归属控制流访问期间合并继承证据的变化。

import ast
from dataclasses import dataclass, field

from pcresolve.ownership.collect.local_class_facts import ClassValue, GuardedResult, merge_values


## Evidence changed since the start of one conditional or repeated suite.
## 一个条件分支或重复执行的语句块开始后变化的证据。
@dataclass
class _Branch:
    scope: object
    writes: set
    track_changes: bool
    original: dict = field(default_factory=dict)
    intermediate: dict = field(default_factory=dict)
    members: set = field(default_factory=set)
    mutations: set = field(default_factory=set)
    aliases: dict = field(default_factory=dict)
    receivers: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)


## Track only the names and object members affected on each control-flow path.
## 仅追踪各控制流路径上受影响的名称和对象成员。
class LocalClassFlowMixin:
    ## Start recording changes in the active lexical scope.
    ## 开始记录当前词法作用域中的变化。
    #
    #  @param track_changes Include intermediate values for loops and handlers.
    #  @return None.
    def _start_inheritance_path(self, track_changes=False):
        self._inheritance_paths.append(
            _Branch(self.current_scope(), self._inheritance_writes, track_changes,
                    fields=self._instance_fields.copy()))

    ## Save lexical values before the first assignment on a path.
    ## 在路径首次赋值前保存词法值。
    #
    #  @param scope Lexical binding owner.
    #  @param name Name being written.
    #  @param rebind Whether a new source binding is about to be created.
    #  @return None.
    def _note_inheritance_binding(self, scope, name, rebind=False):
        for path in reversed(self._inheritance_paths):
            if path.scope is not scope:
                continue
            if rebind:
                path.aliases.pop(name, None)
            if name not in path.original or (rebind and path.track_changes):
                old = self._inheritance_binding_values(name, scope.receiver_binding(name), scope)
                if name not in path.original:
                    path.original[name] = old
                else:
                    previous = path.intermediate.get(name, path.original[name])
                    path.intermediate[name] = merge_values(previous, old)

    ## Track a newly observed write in each open path sharing this function body.
    ## 将新观察到的写入登记到同一函数体的各开放路径。
    #
    #  @param write Object identity and member.
    #  @return None.
    def _add_inheritance_write(self, write):
        if self._instance_fields:
            owner, name = write
            if isinstance(owner, ClassValue):
                if name in (None, "__class__", "__dict__", "__getattribute__", "__setattr__"):
                    for key in list(self._instance_fields):
                        if key[0] == owner or (not owner.construction
                                              and key[0].class_key == owner.class_key):
                            self._instance_fields.pop(key)
                else:
                    self._instance_fields.pop(write, None)
        if write in self._inheritance_writes:
            return
        self._inheritance_writes.add(write)
        for path in self._inheritance_paths:
            if path.writes is self._inheritance_writes:
                path.members.add(write)

    ## Snapshot changed names and member writes, including potential throwing points.
    ## 快照变更的名称与成员写入，可选包含潜在抛出点的绑定。
    #
    #  @param include_changes Retain values seen before intervening reassignments.
    #  @return Changed values and member writes.
    def _inheritance_path(self, include_changes=False):
        path = self._inheritance_paths[-1]
        values = {}
        for name, initial in path.original.items():
            binding = path.scope.receiver_binding(name)
            current = self._inheritance_binding_values(name, binding, path.scope)
            if include_changes:
                current = merge_values(path.intermediate.get(name, initial), current)
            values[name] = current
        return values, path.members.intersection(path.writes), self._instance_fields.copy()

    ## Restore the evidence at entry or at the start of a handler.
    ## 恢复入口或异常处理器开始时的证据。
    #
    #  @param snapshot Optional snapshot for handler entry.
    #  @return None.
    def _restore_inheritance_path(self, snapshot=None):
        path = self._inheritance_paths[-1]
        values, writes, fields = snapshot or ({}, (), path.fields)
        self._instance_fields = fields.copy()
        path.writes.difference_update(path.members)
        path.writes.update(writes)
        for name, initial in path.original.items():
            self._set_inheritance_values(name, values.get(name, initial), path.scope)

    ## Join the reachable exits using only bindings changed in this construct.
    ## 仅合并当前结构中发生变化的绑定和可达出口。
    #
    #  @param exits Exit snapshots, with None for an unexecuted path.
    #  @return None.
    def _finish_inheritance_path(self, *exits):
        path = self._inheritance_paths.pop()
        fields = [state[2] if state else path.fields for state in exits]
        if fields:
            self._instance_fields = {
                key: value for key, value in fields[0].items()
                if all(branch.get(key) == value for branch in fields[1:])}
        path.writes.difference_update(path.members)
        for snapshot in exits:
            if snapshot:
                path.writes.update(snapshot[1])
        for name, initial in path.original.items():
            candidates = [state[0].get(name, initial) if state else initial for state in exits]
            values = candidates[0] if len(candidates) == 1 else merge_values(*candidates)
            self._set_inheritance_values(name, values, path.scope)

    ## Apply potential later iterations to member writes and previously seen calls.
    ## 将可能的后续迭代影响应用到成员写入和已采集的调用。
    #
    #  @param node Loop being exited.
    #  @param first_record First deferred call within this loop.
    #  @return None.
    def _finish_inheritance_loop(self, node, first_record):
        path = self._inheritance_paths[-1]
        literal = (isinstance(node, ast.For)
                   and isinstance(node.iter, (ast.List, ast.Tuple, ast.Set))
                   and not any(isinstance(item, ast.Starred) for item in node.iter.elts))
        if literal and not node.iter.elts:
            self._finish_inheritance_path(None)
            return
        if not literal or len(node.iter.elts) > 1:
            changes, _, _ = self._inheritance_path(include_changes=True)
            for name, member in path.mutations:
                if name in changes:
                    self._write_inheritance_values(changes[name], member)
            for record in self._inheritance_deferred[first_record:]:
                key_name = record.get("_selection_name")
                if key_name in changes and changes[key_name] != (record["_selection_key"],):
                    record.pop("_selected_member", None)
                paths, method = record["function_local_member"]
                receivers = record["_inheritance_receiver_values"]
                name = path.receivers.get(id(record))
                if name in changes and any(value in receivers for value in path.original[name]):
                    receivers = changes[name]
                later = tuple(origin for value in receivers
                              for origin in self._inheritance_member(value, method))
                record["function_local_member"] = merge_values(paths, later), method
        self._finish_inheritance_path(None, self._inheritance_path())

    ## Bind a known iteration identity without inventing a callable owner.
    ## 关联已知的迭代身份，避免虚构可调用对象归属。
    #
    #  @param target Simple loop or comprehension target.
    #  @param values Candidate element identities.
    #  @return None.
    def _bind_inheritance_iteration(self, target, values):
        scope = self.current_scope()
        if target.id not in scope.bindings and any(
                isinstance(v, (ClassValue, GuardedResult)) for v in values):
            self._bind_target_name(target.id, None, target, "iteration")
        self._set_inheritance_values(target.id, values)
        if values:
            self._remember_result_alias(target, values)
