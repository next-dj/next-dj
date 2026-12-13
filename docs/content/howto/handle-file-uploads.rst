.. _howto-file-uploads:

Handle file uploads
===================

Problem
-------

You want a form that accepts a file upload and saves the file alongside a model instance.

Solution
--------

Add a ``FileField`` or ``ImageField`` to the form, render it with the ``{% form %}`` tag, and call ``form.save()`` from the handler.
The tag emits ``enctype="multipart/form-data"`` on its own for any multipart form.
See Django's :doc:`file uploads <django:topics/http/file-uploads>` and :doc:`managing files <django:topics/files>` for how Django stores the uploaded data.

Walkthrough
-----------

Define the model.

.. code-block:: python
   :caption: notes/models.py

   import uuid
   from pathlib import Path

   from django.db import models

   def attachment_path(instance, filename):
       suffix = Path(filename).suffix.lower()[:10]
       return f"attachments/{uuid.uuid4().hex}{suffix}"

   class Attachment(models.Model):
       title = models.CharField(max_length=120)
       file = models.FileField(upload_to=attachment_path)

The callable ``upload_to`` names the stored file on the server and keeps nothing of the uploaded name but its extension, see :doc:`/content/security/file-uploads`.

Define the form.

.. code-block:: python
   :caption: notes/forms.py

   from django.core.exceptions import ValidationError
   from django.core.validators import FileExtensionValidator
   from notes.models import Attachment

   from next.forms import ModelForm
   from next.urls import page_reverse_lazy

   MAX_UPLOAD_BYTES = 5 * 1024 * 1024

   class AttachmentForm(ModelForm):
       class Meta:
           model = Attachment
           fields = ("title", "file")
           success_url = page_reverse_lazy("attachments")
           login_required = True

       def clean_file(self):
           uploaded = self.cleaned_data["file"]
           FileExtensionValidator(["jpg", "jpeg", "png", "pdf"])(uploaded)
           if uploaded.size > MAX_UPLOAD_BYTES:
               raise ValidationError("The file is larger than 5 MB.")
           return uploaded

``AttachmentForm`` registers automatically as ``attachment_form`` via autodiscovery on startup.
The form lives outside the page tree and answers no page rule, so its ``Meta`` states who may post or the dispatcher refuses every upload with a 403, see :ref:`topics-forms-actions-guards`.
``clean_file`` checks the extension and the size, and :doc:`/content/security/file-uploads` adds a check of the bytes themselves.

No manual import is needed in the page module, and no ``on_valid`` override either.
The default ``ModelForm`` implementation saves the instance and redirects to ``Meta.success_url``.
Without ``success_url`` the submission redirects back to the origin page.
See :ref:`topics-forms-actions-success` for the redirect contract.

Render the form.

.. code-block:: jinja
   :caption: notes/pages/attachments/template.djx

   {% form "attachment_form" %}
     {{ form.title }}
     {{ form.file }}
     <button type="submit">Upload</button>
   {% endform %}

The ``{% form %}`` tag detects that ``form.file`` makes the form multipart and emits ``enctype="multipart/form-data"`` on the ``<form>`` element automatically.
An explicit ``enctype="..."`` argument on the tag overrides the automatic value, and no upload form needs that.
The tag also emits the CSRF token and the hidden ``_next_form_origin`` field on its own, so the template adds nothing else.

.. note::

   The walkthrough renders the file input through the plain Django widget, ``{{ form.file }}``.
   To render the file control through a component, give the field ``ComponentFileWidget`` rather than ``ComponentWidget``, a pairing the :checkcode:`next.forms.W003` system check warns about at startup.
   The file widget makes the form multipart on its own, so the ``{% form %}`` tag still needs no ``enctype`` argument.
   See :ref:`topics-forms-field-components-files` for the widget and its component contract.

.. note::

   A ``FormWizard`` takes a file field on its last step only.
   The draft stores the posted data of each step another step follows without its uploads, while the last step is never stored and ``done`` receives its uploads through ``form``.
   The :checkcode:`next.forms.W021` check flags a ``FileField`` or ``ImageField`` on a static wizard step before the last, see :ref:`file fields in a wizard <topics-forms-wizard-files>`.

Configure media storage.

A ``FileField`` writes to ``MEDIA_ROOT`` under the ``upload_to`` subdirectory, and the saved URL is built from ``MEDIA_URL``.
Both settings must be present before any upload is saved.

.. code-block:: python
   :caption: config/settings.py, the added keys

   MEDIA_ROOT = BASE_DIR / "media"
   MEDIA_URL = "/media/"

Serve uploaded files in development.

The file router include lives in the root URLconf alongside Django's :func:`~django.conf.urls.static.static` helper, which exposes ``MEDIA_ROOT`` while ``DEBUG`` is on.
A production deployment serves the same files through the web server instead.

.. code-block:: python
   :caption: config/urls.py

   from django.conf import settings
   from django.conf.urls.static import static
   from django.urls import include, path

   urlpatterns = [
       path("", include("next.urls")),
   ]

   if settings.DEBUG:
       urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

Secure the upload
-----------------

An upload accepts bytes from a visitor, keeps them, and later hands them to another visitor.
The walkthrough already guards the action, names the stored file on the server, and checks the extension and the size of the field.
The rules below finish the policy before the form goes to production.

- Cap the request at the web server, because ``DATA_UPLOAD_MAX_MEMORY_SIZE`` bounds only the non-file part of a multipart body.
- Read the media type from the leading bytes, because the client writes the ``Content-Type`` of every part it sends.

Serve the stored files from a hostname that shares no cookies with the application, with ``Content-Disposition: attachment`` and ``X-Content-Type-Options: nosniff`` on every response.
Refuse SVG unless the project sanitises it, because a browser runs script inside an SVG it renders inline.

:doc:`/content/security/file-uploads` covers each rule with the settings, the validators, and the serving configuration.

Verification
------------

Submit the form with a file while signed in and confirm that the model row is created.
Inspect ``MEDIA_ROOT`` and verify the file appears under ``attachments/`` with a generated name.

A test feeds a fake file into ``NextClient`` with ``SimpleUploadedFile``.
A valid submission redirects to the attachments page, a missing file re-renders the page with its error, and an anonymous upload redirects to the login page and stores nothing.
The tests name the origin with ``origin="/attachments/"``, so the dispatcher can resolve that path and re-render that page on failure.
The path must belong to a routed page, here the attachments page from the walkthrough.
Without a resolvable origin the submission is rejected with HTTP 400, see :doc:`test-a-page-with-actions` for both branches.

.. code-block:: python
   :caption: tests/test_upload.py

   from django.contrib.auth import get_user_model
   from django.core.files.uploadedfile import SimpleUploadedFile
   from notes.models import Attachment

   from next.testing.client import NextClient

   def signed_in() -> NextClient:
       client = NextClient()
       client.force_login(get_user_model().objects.create_user("uploader"))
       return client

   def test_upload(db) -> None:
       fake = SimpleUploadedFile("file.pdf", b"%PDF-1.4")
       response = signed_in().post_action(
           "attachment_form",
           {"title": "First", "file": fake},
           origin="/attachments/",
       )
       assert response.status_code == 302
       assert Attachment.objects.get().file.name != "attachments/file.pdf"

   def test_upload_without_file_rerenders(db) -> None:
       response = signed_in().post_action(
           "attachment_form",
           {"title": "First"},
           origin="/attachments/",
       )
       assert response.status_code == 200
       assert b"This field is required" in response.content

   def test_anonymous_upload_is_refused(db) -> None:
       fake = SimpleUploadedFile("file.pdf", b"%PDF-1.4")
       response = NextClient().post_action(
           "attachment_form",
           {"title": "First", "file": fake},
           origin="/attachments/",
       )
       assert response.status_code == 302
       assert "/login/" in response["Location"]
       assert not Attachment.objects.exists()

See also
--------

.. seealso::

   :doc:`/content/security/file-uploads` for the limits, the validation, and the serving rules.
   :doc:`/content/topics/forms/actions` for handler patterns.
   :doc:`/content/topics/forms/templates` for the form tag.
