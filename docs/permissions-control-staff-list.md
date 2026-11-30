# The Permissions Control panel shows no staff accounts

## The symptom

`Settings → Permissions Control` shows **"Staff Members (0)"** and
"No staff accounts found", although the Users page lists 3 Recruiters and
an HR Manager.

## Why

The panel reads the staff accounts out of the **shared dashboard array**
(`useDashboardData().users`), which is the first page of
`GET /api/users/users/` — **50 accounts**, ids 1–50.

The staff accounts on the live server are ids **13, 73, 80, 703, 751**:

| id | account | role | on page 1? |
|---|---|---|---|
| 13 | admin@sakrshipping.com | Admin | yes — but the panel's filter only accepts `hr` / `hr manager` / `recruiter`, so the Admin is dropped |
| 73 | amro@ | Recruiter | **no** (page 2) |
| 80 | mahmoud@ | HR Manager | **no** (page 2) |
| 703 | asmaarabie@ | Recruiter | **no** (page 12) |
| 751 | rovanasaber@ | Recruiter | **no** (page 13) |

So the panel filtered the first page down to nothing.

Two things had to be true for this to happen:

1. The array holds only the first page. The dashboard asks for
   `?page_size=1000`, but the deployed frontend's `getUsers()` **drops
   `page_size`** (it is in `nonFilterKeys` and only `page` is appended to
   the URL), and the server's settings ignored `page_size` as well.
2. The panel's role filter excludes `admin`.

## The fix (backend, already committed)

**`GET /api/users/users/staff/`** — Admin only — returns every staff
account, whatever the page size:

```json
{
  "count": 4,
  "results": [
    {
      "id": 751,
      "email": "rovanasaber@sakrshipping.com",
      "first_name": "ROVANA",
      "middle_name": "SABER",
      "full_name": "ROVANA SABER",
      "role": "Recruiter",
      "profile_image": "https://backend.sakrshipping.com/media/users/user_751_image.png",
      "is_active": true,
      "granted_permissions": [],
      "permission_count": 0
    }
  ]
}
```

`Admin` is included (the panel can show it; the grants themselves are
still refused for a non-staff account by the permissions endpoint).

Also new: **`?page_size=` is now honoured** on the users, contracts,
companies, interviews, finance, CV-submission and document lists
(`?page_size=1000` returns up to 1000 rows; without it the page size is
still 50, exactly as before).

## What Karim has to change (frontend)

The panel must stop reading the shared array and fetch the staff list.
In `DashboardApp.jsx` → the Staff Permissions Control component, the
staff list is currently built from the context:

```js
// before -- only the first page of users, and the Admin is filtered out
const { users: a, fetchUsers: i } = It();
const X = (a || []).filter((K) => {
  const Z = K?.role?.toLowerCase()?.trim();
  return Z === "hr" || Z === "hr manager" || Z === "hr_manager" || Z === "recruiter";
});
```

**Option A — use the new endpoint (recommended).** One request, always
complete:

```js
// api/usersApi.js
getStaff: async () => {
  const response = await api.get("/users/users/staff/");
  return { staff: response.data.results || [], count: response.data.count || 0 };
},
```

```jsx
// the panel
const [staff, setStaff] = useState([]);

useEffect(() => {
  api.getStaff()
    .then((r) => setStaff(r.staff))
    .catch((e) => console.error("Failed to load staff accounts:", e));
}, []);
```

and filter `staff` instead of `a` — the role filter can stay (the
endpoint returns Admin, HR Manager and Recruiter; the panel may keep or
drop the Admin row, that is a UI choice).

**Option B — one-line change, no new endpoint.** The users list already
supports a role filter with several roles at once:

```js
const response = await api.get("/users/users/?role=HR Manager,Recruiter");
```

This returns the 4 accounts (verified live: `?role=HR%20Manager,Recruiter`
→ `count=4`). Option A is better: it is one small request instead of a
user list, and it cannot break when the staff accounts move to another
page.

**Option C — keep the shared array but make it complete.** The deployed
`getUsers()` drops `page_size`. If it were sent, the context would hold
every account and the panel would work unchanged:

```js
// api/usersApi.js -- getUsers()
if (t.page) s.append("page", t.page);
if (t.page_size) s.append("page_size", t.page_size);   // <-- add this
```

The backend now honours `page_size`, so this one line is enough. This
also fixes the dashboard's other reference lists (the typeahead in the
search fields already asks for `page_size=20` and gets 50).

## Deploy (backend)

```bash
cd /opt/sakr/Sakr-Manning-Agency-Backend
git fetch origin && git reset --hard origin/server-updates
MASTER=$(pgrep -f "gunicorn saker.wsgi:application" | sort -n | head -1)
kill -HUP "$MASTER"
```

No migration is needed for this change.

## Tests

`api/tests.py` — `StaffListEndpointTests` (7 tests): the endpoint returns
every staff account even when they sit on page 2 and 3, the rows carry
what the panel needs, an HR Manager and a Recruiter are refused, and the
users list honours `?page_size=` while keeping the 50-row default.
