"""Pagination that lets the client ask for a page size.

The repository's settings declare ``PAGE_SIZE_QUERY_PARAM = 'page_size'``,
but the settings module the server actually runs with does not, so
``?page_size=1000`` was silently ignored and every list came back with the
default 50 rows.

That matters: the dashboard loads its reference data with
``GET /api/users/users/?page_size=1000`` and got 50 rows instead. The
Permissions Control panel reads its staff accounts out of that array, and
the staff (ids 73, 80, 703, 751) are on pages 2 and 3 -- so the panel
showed "Staff Members (0)".

Setting the class **on the viewset** rather than in the settings makes it
work whatever the settings module contains.
"""

from rest_framework.pagination import PageNumberPagination


class PageSizePagination(PageNumberPagination):
    """``PageNumberPagination`` that honours ``?page_size=...``.

    ``?page_size=1000`` returns up to 1000 rows in one page; without it the
    default page size (50) applies, exactly as before.
    """

    page_size_query_param = 'page_size'
    max_page_size = 1000
