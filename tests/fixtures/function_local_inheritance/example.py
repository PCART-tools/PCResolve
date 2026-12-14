from lib_a import Base as A
import lib_b.sub as b


def first():
    class Child(A):
        def own(self):
            pass

    obj = Child()
    obj.run()
    obj.own()
    Child.validate()

    class Child(b.Base):
        pass

    new = Child()
    obj.after_redefinition()
    new.after_redefinition()
    output = new(1)
    output.result_method()


def second():
    class Child(b.Base):
        count = 1

    Child.validate()
    obj: Child = Child()
    obj.before_patch()
    obj.patched = lambda: None
    obj.patched()
    setattr(Child, "class_patch", lambda: None)
    obj.class_patch()
    obj.unrelated()
    alias = obj
    alias.alias_patch = lambda: None
    obj.alias_patch()
    capture = [alias]
    capture[0].container_patch = lambda: None
    obj.container_patch()


def ambiguous(flag, replacement):
    class Child(A):
        pass

    obj = Child()
    if flag:
        obj = replacement
    obj.branch_method()
    if flag:
        del obj
    else:
        obj = Child()
    obj.deleted_method()


def instance_shadow():
    class Child(A):
        def __init__(self):
            self.replaced = lambda: None

    obj = Child()
    obj.replaced()
    obj.inherited()


def local_import():
    from lib_c import Base

    class Child(Base):
        pass

    Base = object
    obj = Child()
    obj.imported_at_definition()
