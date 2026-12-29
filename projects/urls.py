from django.urls import path

from . import views

app_name = 'projects'

urlpatterns = [
    path('', views.home, name='home'),
    path('projects/new/', views.project_create, name='create'),
    path('projects/<int:pk>/', views.project_detail, name='detail'),
    path('projects/<int:pk>/edit/', views.project_edit, name='edit'),
    path('projects/<int:pk>/archive/', views.project_archive, name='archive'),
    path('projects/<int:pk>/restore/', views.project_restore, name='restore'),
    path('projects/<int:pk>/tasks/add/', views.task_add, name='task_add'),
    path('projects/<int:pk>/tasks/<int:task_pk>/toggle/', views.task_toggle, name='task_toggle'),
    path('projects/<int:pk>/tasks/<int:task_pk>/delete/', views.task_delete, name='task_delete'),
    path('projects/<int:pk>/tasks/<int:task_pk>/transition/', views.task_transition, name='task_transition'),
    path('projects/<int:pk>/tasks/<int:task_pk>/cases/new/', views.case_create, name='case_create'),
    path('projects/<int:pk>/tasks/<int:task_pk>/packet/', views.task_packet, name='task_packet'),
    path('projects/<int:pk>/tasks/<int:task_pk>/accept/', views.task_accept, name='task_accept'),
    path('projects/<int:pk>/tasks/<int:task_pk>/rework/', views.task_rework, name='task_rework'),
    path('projects/<int:pk>/candidates/new/', views.candidate_create, name='candidate_create'),
    path('projects/<int:pk>/cases/<int:case_pk>/evidence/new/', views.evidence_create, name='evidence_create'),
    path('projects/<int:pk>/export/', views.project_export, name='export'),
    path('projects/<int:pk>/requirements/new/', views.requirement_create, name='requirement_create'),
    path('projects/<int:pk>/requirements/<int:req_pk>/revisions/new/', views.requirement_revision_create, name='revision_create'),
    path('projects/<int:pk>/requirements/<int:req_pk>/revisions/<int:rev_pk>/accept/', views.requirement_revision_accept, name='revision_accept'),
    path('projects/<int:pk>/decisions/new/', views.decision_create, name='decision_create'),
    path('projects/<int:pk>/decisions/<int:dec_pk>/supersede/', views.decision_supersede, name='decision_supersede'),
    path('templates/', views.template_list, name='template_list'),
    path('templates/new/', views.template_create, name='template_create'),
    path('templates/<int:pk>/edit/', views.template_edit, name='template_edit'),
    path('templates/<int:pk>/delete/', views.template_delete, name='template_delete'),
]
