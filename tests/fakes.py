class FakeEntity:
    def __init__(self, step_id, ifc_class, refs=(), supers=(), **attributes):
        self._id = step_id
        self._class = ifc_class
        self.refs = tuple(refs)
        self._supers = set(supers)
        for name, value in attributes.items():
            setattr(self, name, value)

    def id(self):
        return self._id

    def is_a(self, name=None):
        if name is None:
            return self._class
        return name == self._class or name in self._supers

    def __iter__(self):
        return iter(self.refs)
