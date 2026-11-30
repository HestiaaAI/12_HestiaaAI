from django.urls import path

from . import views

app_name = "community"

urlpatterns = [
    path("", views.home, name="home"),
    path("join/", views.join, name="join"),
    path("leave/", views.leave, name="leave"),
    path("posts/new/", views.new_post, name="new-post"),
    path("posts/<int:post_id>/respond/", views.respond, name="respond"),
    path("events/<int:post_id>/", views.event_room, name="event-room"),
    path("events/<int:post_id>/chat/", views.event_chat, name="event-chat"),
    path("events/<int:post_id>/chat/send/", views.event_chat_send, name="event-chat-send"),
    path("posts/<int:post_id>/close/", views.close_post, name="close-post"),
    path("manage/", views.manage, name="manage"),
    path("manage/create/", views.create_building, name="create-building"),
    path("manage/passes/new/", views.new_pass, name="new-pass"),
    path("manage/households/<int:connection_id>/remove/", views.remove_household, name="remove-household"),
]
