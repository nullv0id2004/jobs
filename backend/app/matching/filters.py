"""Hard SQL filters for matching (blueprint §11.1).

Structured attributes belong in SQL, not in embedding space: a vector search
will happily return a Berlin role to a Bengaluru candidate; a where clause
will not.
"""

from __future__ import annotations

# The §11.1 predicate, verbatim. Named params :country and :region are
# translated to driver placeholders by the caller (retrieval).
#
# Two deliberate choices (§11.1):
# - Remote is region-scoped; a null remote_region (source did not say) PASSES
#   the filter and is rendered with a confirm-eligibility tag downstream.
# - function_family is deliberately absent: it is classifier output, and a
#   hard filter on a wrong classification hides a good match invisibly. It is
#   a ranking boost in retrieval and an instruction in the rerank instead.
_HARD_FILTER = """\
where status = 'ACTIVE'
  and seniority_outcome in ('SENIOR_EXPLICIT','SENIOR_INFERRED_HIGH','SENIOR_INFERRED_MEDIUM')
  and (
        location_country = :country
        or (is_remote and (remote_region is null or remote_region in (:region, 'GLOBAL')))
      )"""


def hard_filter_sql() -> str:
    """Return the §11.1 predicate exactly, with :country / :region params."""
    return _HARD_FILTER
