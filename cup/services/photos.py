"""Profile pictures: every upload is scaled down and re-encoded before it is stored.

A phone photo of 10 MB becomes about 100-200 KB plus a few KB for the small square version, and
there is only one picture per person (the old files are deleted). So uploads can't fill the disk,
and regular photos never have to be turned away. Re-encoding also drops the metadata (phones write
the GPS position into photos)."""

from __future__ import annotations

import io
import secrets
from dataclasses import dataclass

from django import forms
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.translation import gettext as _, gettext_lazy
from PIL import Image, ImageOps

MAX_UPLOAD_MB = 18  # nginx accepts 20 MB per request
# JPEGs are read scaled down (only Pillow's own limit of about 179 megapixels applies); other formats
# have to be unpacked completely, which takes 4 bytes of memory per pixel
MAX_PIXELS_UNSCALED = 50_000_000
FORMATS = ("JPEG", "PNG", "WEBP", "GIF")  # JPEG includes MPO, the JPEGs of some phones
LARGE = 1000  # longest side in pixels
SMALL = 160  # square
BACKGROUND = "#2a3b4a"  # behind transparent pictures (colour of the cards)


@dataclass
class Photo:
    large: bytes
    small: bytes


def _jpeg(img: Image.Image, quality: int) -> bytes:
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def process(file) -> Photo:
    """Raises ValueError with a readable text if the file can't be used."""
    unreadable = _("This file can't be read as a photo. Please use a JPEG or PNG.")
    file.seek(0)
    try:
        img = Image.open(file, formats=FORMATS)
    except Image.DecompressionBombError:
        raise ValueError(_("This picture has too many pixels.")) from None
    except Exception:  # Pillow raises many kinds of errors for broken files
        raise ValueError(unreadable) from None
    if img.format not in ("JPEG", "MPO") and img.width * img.height > MAX_PIXELS_UNSCALED:
        raise ValueError(_("This picture has too many pixels."))
    try:
        img.draft("RGB", (LARGE * 2, LARGE * 2))  # JPEG: decode at reduced size, saves memory and time
        img = ImageOps.exif_transpose(img)  # phones store portrait photos lying on the side
        img.thumbnail((LARGE, LARGE), Image.Resampling.LANCZOS)
        if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
            img = img.convert("RGBA")
            base = Image.new("RGBA", img.size, BACKGROUND)
            img = Image.alpha_composite(base, img)
        img = img.convert("RGB")
        # faces are usually in the upper part of a portrait photo
        small = ImageOps.fit(img, (SMALL, SMALL), Image.Resampling.LANCZOS, centering=(0.5, 0.3))
        img.info.clear()
        small.info.clear()
        return Photo(_jpeg(img, 85), _jpeg(small, 82))
    except Exception:
        raise ValueError(unreadable) from None


def _delete_later(*files) -> None:
    """Delete stored files once the database change is certain."""
    for f in files:
        if f:
            transaction.on_commit(lambda storage=f.storage, name=f.name: storage.delete(name))


def set_photo(person, photo: Photo) -> None:
    _delete_later(person.photo, person.photo_small)
    name = secrets.token_hex(12)  # not guessable, and browsers never show an old cached picture
    person.photo.save(f"{name}.jpg", ContentFile(photo.large), save=False)
    person.photo_small.save(f"{name}-s.jpg", ContentFile(photo.small), save=False)
    person.save(update_fields=["photo", "photo_small"])


def remove_photo(person) -> None:
    _delete_later(person.photo, person.photo_small)
    person.photo = person.photo_small = ""
    person.save(update_fields=["photo", "photo_small"])


class PhotoField(forms.FileField):
    """Cleans to a processed Photo (or None if nothing was uploaded)."""

    widget = forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"})  # iPhones then send HEIC as JPEG

    def clean(self, data, initial=None):
        file = super().clean(data, None)
        if not file:
            return None
        if file.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise forms.ValidationError(_("The file is larger than %(mb)s MB.") % {"mb": MAX_UPLOAD_MB})
        try:
            return process(file)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None


class PhotoFormMixin(forms.Form):
    photo = PhotoField(required=False, label=gettext_lazy("Photo"))
    remove_photo = forms.BooleanField(required=False, label=gettext_lazy("Remove photo"),
                                      widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))

    def save_photo(self, person) -> None:
        if self.cleaned_data.get("photo"):
            set_photo(person, self.cleaned_data["photo"])
        elif self.cleaned_data.get("remove_photo"):
            remove_photo(person)
