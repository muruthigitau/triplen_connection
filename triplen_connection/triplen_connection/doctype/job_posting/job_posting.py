# Copyright (c) 2026, David Gitau and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.model.document import Document


class JobPosting(Document):
	def after_insert(self):
		frappe.enqueue(
			"triplen_connection.triplen_connection.doctype.job_posting.job_posting.prepare_and_enqueue_batch",
			docname=self.name,
			queue="default",
			enqueue_after_commit=True,
		)


def prepare_and_enqueue_batch(docname):
	if not frappe.db.exists("Email Template", "Job Posting"):
		frappe.throw(_("Email Template 'Job Posting' not found"))

	active_users = frappe.get_all(
		"Caregiver Membership",
		filters={"status": "Active", "user": ["is", "set"]},
		pluck="user",
	)
	if not active_users:
		return

	recipients = frappe.get_all(
		"User",
		filters={"name": ["in", list(set(active_users))], "enabled": 1, "email": ["is", "set"]},
		pluck="email",
	)

	cache_key = f"job_posting_pending_emails:{docname}"
	frappe.cache().set_value(cache_key, json.dumps(list(set(recipients))))
	enqueue_up_to_hourly_cap(docname)


def enqueue_up_to_hourly_cap(docname, hourly_limit=100):
	from datetime import timedelta

	from frappe.utils import now_datetime

	cache_key = f"job_posting_pending_emails:{docname}"
	raw_pending = frappe.cache().get_value(cache_key)
	if not raw_pending:
		return

	pending = json.loads(raw_pending)
	if not pending:
		frappe.cache().delete_value(cache_key)
		return

	one_hour_ago = now_datetime() - timedelta(hours=1)
	already_queued = frappe.db.count(
		"Email Queue",
		filters={"creation": [">=", one_hour_ago]},
	)

	available_slots = max(0, hourly_limit - already_queued)
	if available_slots == 0:
		return

	batch = pending[:available_slots]
	remaining = pending[available_slots:]

	doc = frappe.get_doc("JobPosting", docname)
	email_template = frappe.get_doc("Email Template", "Job Posting")
	content = email_template.response_html or email_template.response
	subject = email_template.subject or _("New Job Opening: {0}").format(doc.title)

	for email in batch:
		message = frappe.render_template(content, {"doc": doc, "recipient_email": email})
		frappe.sendmail(
			recipients=email,
			subject=subject,
			message=message,
			now=False,
		)

	if remaining:
		frappe.cache().set_value(cache_key, json.dumps(remaining))
	else:
		frappe.cache().delete_value(cache_key)


def process_pending_job_email_batches():
	keys = frappe.cache().get_keys("job_posting_pending_emails:*")
	for key in keys:
		key_str = key.decode("utf-8") if isinstance(key, bytes) else key
		docname = key_str.split(":", 1)[1]
		enqueue_up_to_hourly_cap(docname=docname, hourly_limit=100)
