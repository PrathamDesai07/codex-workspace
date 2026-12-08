cdef inline void set_column(object frame, object key, object values) except *:
    # pandas 2.x uses the caller's reference count when detecting writes to a
    # temporary. A bound method holds the frame while its column is replaced.
    frame.__setitem__(key, values)
