"""ApplyMate — Prototype Dashboard"""

import requests
import streamlit as st

API = "http://localhost:8000"

st.set_page_config(page_title="ApplyMate", page_icon="🎯", layout="wide")

st.title("🎯 ApplyMate — AI Placement Assistant")

# ── helpers ──────────────────────────────────────────────────────────────────

def get(path: str) -> list | dict:
    try:
        r = requests.get(f"{API}{path}", timeout=10)
        return r.json()
    except Exception as e:
        st.error(f"API error: {e}")
        return []


def post(path: str, payload: dict, timeout: int = 60) -> dict:
    try:
        r = requests.post(f"{API}{path}", json=payload, timeout=timeout)
        return r.json()
    except Exception as e:
        st.error(f"API error: {e}")
        return {}


def patch(path: str, payload: dict) -> dict:
    try:
        r = requests.patch(f"{API}{path}", json=payload, timeout=10)
        return r.json()
    except Exception as e:
        st.error(f"API error: {e}")
        return {}

# ── sidebar — pick student ────────────────────────────────────────────────────

students = get("/students")
if not students:
    st.warning("No students found. Is the server running at localhost:8000?")
    st.stop()

student_names = {s["id"]: f"{s['name']} (ID {s['id']})" for s in students}
selected_id = st.sidebar.selectbox("Student", options=list(student_names.keys()), format_func=lambda x: student_names[x])
student = next(s for s in students if s["id"] == selected_id)

st.sidebar.markdown("---")
st.sidebar.markdown(f"**Branch:** {student['branch']}  \n**CGPA:** {student['cgpa']}  \n**Grad year:** {student['graduation_year']}")

# ── tabs ──────────────────────────────────────────────────────────────────────

tab1, tab2, tab3, tab4, tab5 = st.tabs(["📨 Submit Announcement", "📋 Applications", "🔔 Reminders", "📧 Gmail Sync", "⚙️ Student Profile"])

# ══════════════════════════════════════════════════════════════════════════════
# TAB 1 — submit announcement
# ══════════════════════════════════════════════════════════════════════════════
with tab1:
    st.subheader("Paste a job / internship announcement")
    st.caption("The AI will extract details, check your eligibility, and schedule reminders automatically.")

    example = (
        "TCS is hiring B.Tech students for the role of Software Engineer.\n"
        "Eligible branches: CSE, IT, ECE. Minimum CGPA: 7.0. Batch: 2027.\n"
        "Deadline to apply: 28 December 2026.\n"
        "Apply here: https://tcs.com/careers/campus"
    )
    announcement = st.text_area("Announcement text", value=example, height=160)

    if st.button("🚀 Submit & Analyse", type="primary"):
        with st.spinner("Sending to pipeline… (this may take 10–20 seconds)"):
            result = post("/messages", {"student_id": selected_id, "body": announcement, "platform": "manual"})

        if result.get("id"):
            st.success("Message processed!")
            msg_id = result["id"]

            col1, col2 = st.columns(2)
            with col1:
                st.markdown(f"**Message ID:** {msg_id}")
                st.markdown(f"**Classification:** `{result.get('classification') or 'not classified'}`")
            with col2:
                st.markdown(f"**Status:** `{result.get('status', 'n/a')}`")

            if not result.get("classification"):
                st.warning("The AI didn't recognise this as a job/internship announcement. Try removing any WhatsApp channel links or unrelated text at the bottom.")
            elif result.get("classification") not in ("placement_opportunity", "internship"):
                st.warning(f"Classified as `{result.get('classification')}` — not treated as a new opportunity. Only `placement_opportunity` and `internship` create applications.")
            else:
                apps = get("/applications")
                my_apps = [a for a in apps if a.get("student_id") == selected_id]
                matched = [a for a in my_apps if a.get("message_id") == msg_id]
                if not matched:
                    matched = sorted(my_apps, key=lambda a: a["id"], reverse=True)
                if matched:
                    latest = matched[0]
                    opp = get(f"/opportunities/{latest['opportunity_id']}")
                    st.markdown("---")
                    st.markdown("### 📌 Opportunity extracted")
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Company", opp.get("company", "—"))
                    c2.metric("Role", opp.get("role", "—"))
                    c3.metric("Deadline", (opp.get("deadline") or "—")[:10])
                    c1.metric("Eligibility result", latest.get("eligibility_result", "—"))
                    c2.metric("Credibility", opp.get("credibility_status", "—"))
                    c3.metric("Priority", latest.get("priority", "—"))
                else:
                    st.info("No application was created — the opportunity may have been filtered as duplicate or ineligible.")

# ══════════════════════════════════════════════════════════════════════════════
# TAB 2 — applications
# ══════════════════════════════════════════════════════════════════════════════
with tab2:
    st.subheader("Your Applications")
    if st.button("🔄 Refresh"):
        st.rerun()

    apps = get("/applications")
    my_apps = [a for a in apps if a.get("student_id") == selected_id]

    if not my_apps:
        st.info("No applications yet. Submit an announcement in the first tab.")
    else:
        for app in reversed(my_apps):
            opp = get(f"/opportunities/{app['opportunity_id']}")
            status = app.get("status", "pending")
            status_emoji = {"applied": "✅", "not_interested": "❌", "pending": "⏳", "expired": "💀"}.get(status, "❓")

            with st.expander(f"{status_emoji} {opp.get('company','?')} — {opp.get('role','?')} | {status.upper()}"):
                c1, c2, c3 = st.columns(3)
                c1.metric("Deadline", (opp.get("deadline") or "—")[:10])
                c2.metric("Eligibility", app.get("eligibility_result", "—"))
                c3.metric("Credibility", opp.get("credibility_status", "—"))

                if opp.get("application_url"):
                    st.markdown(f"[🔗 Apply here]({opp['application_url']})")

                if status not in ("applied", "not_interested", "expired"):
                    col_a, col_b = st.columns(2)
                    if col_a.button("✅ Mark as Applied", key=f"apply_{app['id']}"):
                        patch(f"/applications/{app['id']}", {"status": "applied"})
                        st.success("Marked as applied! Reminders cancelled.")
                        st.rerun()
                    if col_b.button("❌ Not Interested", key=f"nope_{app['id']}"):
                        patch(f"/applications/{app['id']}", {"status": "not_interested"})
                        st.info("Marked as not interested.")
                        st.rerun()

# ══════════════════════════════════════════════════════════════════════════════
# TAB 3 — reminders
# ══════════════════════════════════════════════════════════════════════════════
with tab3:
    st.subheader("Reminders")
    if st.button("🔄 Refresh ", key="ref_rem"):
        st.rerun()

    apps = get("/applications")
    my_apps = [a for a in apps if a.get("student_id") == selected_id and a.get("status") not in ("applied", "not_interested", "expired")]

    if not my_apps:
        st.info("No pending applications with reminders.")
    else:
        for app in my_apps:
            opp = get(f"/opportunities/{app['opportunity_id']}")
            reminders = get(f"/applications/{app['id']}/reminders")
            st.markdown(f"**{opp.get('company','?')} — {opp.get('role','?')}**")

            if not reminders:
                st.caption("No reminders found.")
            else:
                for rem in reminders:
                    r_status = rem.get("status", "?")
                    r_type = rem.get("type", "?")
                    scheduled = rem.get("scheduled_at", "")[:16].replace("T", " ")
                    offset = rem.get("offset_hours", "?")
                    emoji = {"pending": "⏳", "sent": "✅", "cancelled": "❌", "failed": "💥"}.get(r_status, "❓")
                    st.markdown(f"- {emoji} `{r_type}` — {offset}h before deadline — scheduled: `{scheduled}` — status: **{r_status}**")

            if st.button(f"🔔 Fire next reminder now", key=f"fire_{app['id']}"):
                res = post(f"/demo/reminders/{app['id']}/fire-now", {})
                if res.get("detail"):
                    st.warning(res["detail"])
                else:
                    st.success("Reminder fired!")
                st.rerun()

            st.markdown("---")

# ══════════════════════════════════════════════════════════════════════════════
# TAB 4 — Gmail Sync
# ══════════════════════════════════════════════════════════════════════════════
with tab4:
    st.subheader("Gmail Sync")

    # ── connection status ─────────────────────────────────────────────────────
    token_path = "/home/pritesh/Desktop/applymate/tokens/gmail_token.json"
    try:
        import json as _json
        with open(token_path) as f:
            tok = _json.load(f)
        connected_student = tok.get("student_id")
        connected = connected_student == selected_id
    except Exception:
        connected = False

    if connected:
        st.success(f"✅ Gmail connected for student ID {selected_id}")
    else:
        st.warning("⚠️ Gmail not connected for this student.")
        st.markdown(f"[🔗 Connect Gmail](http://localhost:8000/gmail/connect?student_id={selected_id})")

    st.markdown("---")

    # ── sync button ───────────────────────────────────────────────────────────
    col1, col2 = st.columns([2, 1])
    with col1:
        if st.button("🔄 Sync Gmail Now", type="primary", disabled=not connected):
            with st.spinner("Syncing inbox... (may take up to 2 minutes)"):
                result = post(f"/gmail/sync?student_id={selected_id}", {}, timeout=180)
            if result.get("detail"):
                if "Reconnect" in str(result["detail"]) or "expired" in str(result["detail"]):
                    st.error("Gmail token expired. Use the Connect link above.")
                else:
                    st.error(result["detail"])
            else:
                st.success("Sync complete!")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Imported", result.get("imported", 0))
                c2.metric("Skipped", result.get("skipped", 0))
                c3.metric("Confirmations", result.get("confirmations", 0))
                c4.metric("Failed", result.get("failed", 0))
    with col2:
        if connected:
            if st.button("🔌 Disconnect Gmail"):
                post("/gmail/disconnect", {})
                st.info("Disconnected. Token removed.")
                st.rerun()

    st.markdown("---")

    # ── watched senders ───────────────────────────────────────────────────────
    st.markdown("### 👀 Watched Senders")
    st.caption("Only emails from these addresses/domains are processed during sync.")

    senders = get(f"/students/{selected_id}/watched-senders")
    if not senders:
        st.info("No watched senders yet. Add one below.")
    else:
        for s in senders:
            c1, c2, c3 = st.columns([3, 2, 1])
            c1.markdown(f"`{s.get('value')}`")
            c2.markdown(f"{s.get('label', '')} {'🔒 trusted' if s.get('trusted_tag') else ''}")
            if c3.button("❌ Remove", key=f"del_sender_{s['id']}"):
                try:
                    requests.delete(f"{API}/watched-senders/{s['id']}", timeout=10)
                    st.success(f"Removed {s.get('value')}")
                    st.rerun()
                except Exception as e:
                    st.error(str(e))

    st.markdown("---")
    with st.expander("➕ Add watched sender"):
        ws_kind = st.selectbox("Type", ["email_address", "email_domain"], key="ws_kind")
        ws_value = st.text_input("Value (e.g. placements@college.edu or college.edu)", key="ws_value")
        ws_label = st.text_input("Label (e.g. Placement Cell)", key="ws_label")
        if st.button("Add", key="ws_add"):
            if ws_value:
                r = post(f"/students/{selected_id}/watched-senders", {
                    "kind": ws_kind,
                    "value": ws_value,
                    "label": ws_label,
                    "trusted_tag": True,
                })
                if r.get("id"):
                    st.success(f"Added: {ws_value}")
                    st.rerun()
                else:
                    st.error(str(r))
            else:
                st.warning("Enter a value first.")

    st.markdown("---")
    st.caption("ℹ️ Auto-sync runs every 15 minutes in the background. Replies like **'applied CompanyName'** automatically cancel reminders.")


# ══════════════════════════════════════════════════════════════════════════════
# TAB 5 — student profile
# ══════════════════════════════════════════════════════════════════════════════
with tab5:
    st.subheader("Student Profile")

    with st.expander("✏️ Edit Profile", expanded=False):
        with st.form("edit_profile"):
            c1, c2 = st.columns(2)
            name = c1.text_input("Name", value=student.get("name", ""))
            email = c2.text_input("Email", value=student.get("email", ""))
            phone = c1.text_input("Phone (e.g. +919XXXXXXXXX)", value=student.get("phone", ""))
            branch = c2.text_input("Branch (e.g. CSE)", value=student.get("branch", ""))
            degree = c1.text_input("Degree (e.g. B.Tech)", value=student.get("degree", ""))
            cgpa = c2.number_input("CGPA", min_value=0.0, max_value=10.0, step=0.1, value=float(student.get("cgpa") or 0))
            grad_year = c1.number_input("Graduation Year", min_value=2024, max_value=2030, step=1, value=int(student.get("graduation_year") or 2027))
            submitted = st.form_submit_button("💾 Save")
            if submitted:
                r = patch(f"/students/{selected_id}", {
                    "name": name,
                    "email": email,
                    "phone": phone,
                    "branch": branch,
                    "degree": degree,
                    "cgpa": cgpa,
                    "graduation_year": grad_year,
                })
                if r.get("id"):
                    st.success("Profile updated!")
                    st.rerun()
                else:
                    st.error(str(r))

    st.markdown("---")
    st.markdown("### ➕ Add Another Student")
    with st.expander("Create new student account"):
        with st.form("new_student"):
            c1, c2 = st.columns(2)
            ns_name = c1.text_input("Name")
            ns_email = c2.text_input("Email")
            ns_phone = c1.text_input("Phone (e.g. +919XXXXXXXXX)")
            ns_branch = c2.text_input("Branch (e.g. CSE)")
            ns_degree = c1.text_input("Degree (e.g. B.Tech)")
            ns_cgpa = c2.number_input("CGPA", min_value=0.0, max_value=10.0, step=0.1, value=7.0)
            ns_year = c1.number_input("Graduation Year", min_value=2024, max_value=2030, step=1, value=2027)
            ns_submitted = st.form_submit_button("Create Student")
            if ns_submitted:
                if not ns_name or not ns_email:
                    st.warning("Name and email are required.")
                else:
                    r = post("/students", {
                        "name": ns_name,
                        "email": ns_email,
                        "phone": ns_phone,
                        "branch": ns_branch,
                        "degree": ns_degree,
                        "cgpa": ns_cgpa,
                        "graduation_year": ns_year,
                        "reminders_enabled": True,
                        "call_consent": True,
                        "calls_enabled": True,
                        "call_window_start": "09:00:00",
                        "call_window_end": "21:00:00",
                        "timezone": "Asia/Kolkata",
                    })
                    if r.get("id"):
                        st.success(f"Student created! ID: {r['id']} — refresh the page to switch to them.")
                    else:
                        st.error(str(r))

    st.markdown("---")
    st.markdown("### Current Profile")
    st.json(student)
