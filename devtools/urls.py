from django.urls import path

from . import views

urlpatterns = [
    path("act-as/", views.act_as, name="dev_act_as"),
    path("clock/", views.set_clock, name="dev_clock"),
    path("simulate/", views.simulate, name="dev_simulate"),
    path("reset-demo/", views.reset_demo, name="dev_reset_demo"),
    path("reset-results/", views.reset_results, name="dev_reset_results"),
]
