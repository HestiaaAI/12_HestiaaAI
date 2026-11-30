from django import forms

from .models import CommunityPost, PostParticipation


class ApartmentPassForm(forms.Form):
    apartment_pass = forms.CharField(max_length=128, label="Apartment pass")


class CommunityPostForm(forms.Form):
    kind = forms.ChoiceField(choices=CommunityPost.Kind.choices, label="What are you sharing?")
    title = forms.CharField(max_length=120)
    body = forms.CharField(max_length=1000, widget=forms.Textarea(attrs={"rows": 4}))
    quantity_details = forms.CharField(max_length=120, required=False, label="Amount or details")
    event_at = forms.DateTimeField(required=False, widget=forms.DateTimeInput(attrs={"type": "datetime-local"}), label="When")
    location = forms.CharField(max_length=120, required=False)


class ResponseForm(forms.Form):
    response = forms.ChoiceField(choices=())
    contribution = forms.CharField(max_length=160, required=False)

    def __init__(self, *args, post_kind, **kwargs):
        super().__init__(*args, **kwargs)
        post = CommunityPost(kind=post_kind)
        self.fields["response"].choices = post.response_choices()
        self.fields["contribution"].label = post.response_detail_label()


class BuildingForm(forms.Form):
    name = forms.CharField(max_length=120)
    address_label = forms.CharField(max_length=180, help_text="Shown only to approved residents.")
    manager_username = forms.CharField(max_length=150)


class NewPassForm(forms.Form):
    community_id = forms.IntegerField(widget=forms.HiddenInput)
    apartment_label = forms.CharField(max_length=40)
