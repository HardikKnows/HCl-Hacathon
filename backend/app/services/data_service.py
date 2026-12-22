"""
Single shared access point to the cleaned dataset.

WHY A SERVICE INSTEAD OF READING EXCEL IN EVERY ENDPOINT
--------------------------------------------------------
Reading and cleaning the workbook takes around a second. Doing it on every
API request would make the dashboard slow, and different endpoints could end
up seeing different data. Instead we load the workbook ONCE, cache the result
in memory, and every endpoint and engine reads from that same cached copy.

``functools.lru_cache(maxsize=1)`` turns ``get_bundle()`` into a lazy
singleton: the first call loads the data, and later calls return the same
object instantly. ``reload_bundle()`` clears the cache, so POST
/api/analysis/run can pick up an edited workbook without restarting the server.
"""

from functools import lru_cache

from app.data.loader import DataBundle, load_data_bundle


@lru_cache(maxsize=1)
def get_bundle() -> DataBundle:
    """Return the cached, cleaned dataset (loading it on first use)."""
    return load_data_bundle()


def reload_bundle() -> DataBundle:
    """Discard the cached dataset and load the workbook again from disk."""
    get_bundle.cache_clear()
    return get_bundle()
