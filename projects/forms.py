from django import forms

from .models import EvidenceRecord, Project, ProjectTemplate, Tag, Task
from .services import get_or_create_tags, parse_tag_names


class ProjectForm(forms.ModelForm):
    new_tags = forms.CharField(
        required=False,
        label='Add new tags',
        help_text='Comma-separated tags (for example: web, ai, internal).',
        widget=forms.TextInput(attrs={'placeholder': 'e.g. web, ai, internal'}),
    )

    class Meta:
        model = Project
        fields = ['title', 'brief', 'status', 'due_date', 'tags']
        widgets = {
            'title': forms.TextInput(attrs={'placeholder': 'Project title'}),
            'brief': forms.Textarea(
                attrs={'rows': 4, 'placeholder': 'Short description or goals (optional)'}
            ),
            'due_date': forms.DateInput(attrs={'type': 'date'}),
            'tags': forms.CheckboxSelectMultiple(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tags'].queryset = Tag.objects.all()
        self.fields['tags'].required = False
        self.fields['due_date'].required = False

    def clean_new_tags(self):
        raw = self.cleaned_data.get('new_tags', '')
        for name in parse_tag_names(raw):
            if len(name) > 50:
                raise forms.ValidationError(
                    f'Tag "{name[:20]}..." must be 50 characters or fewer.'
                )
        return raw

    def save(self, commit=True):
        project = super().save(commit=False)
        if commit:
            project.save()
            self.save_m2m()
            extra_tags = get_or_create_tags(self.cleaned_data.get('new_tags', ''))
            if extra_tags:
                project.tags.add(*extra_tags)
        return project


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ['title']
        widgets = {
            'title': forms.TextInput(attrs={'placeholder': 'Add a task...'}),
        }
        labels = {
            'title': 'New task',
        }


class ProjectTemplateForm(forms.ModelForm):
    new_tags = forms.CharField(
        required=False,
        label='Add new tags',
        help_text='Comma-separated tags to attach when creating from this template.',
        widget=forms.TextInput(attrs={'placeholder': 'e.g. client, prototype'}),
    )

    class Meta:
        model = ProjectTemplate
        fields = [
            'name',
            'description',
            'default_brief',
            'default_status',
            'starter_tasks',
            'tags',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'Template name'}),
            'description': forms.TextInput(
                attrs={'placeholder': 'Short summary of when to use this template'}
            ),
            'default_brief': forms.Textarea(
                attrs={'rows': 4, 'placeholder': 'Reusable project brief'}
            ),
            'starter_tasks': forms.Textarea(
                attrs={
                    'rows': 4,
                    'placeholder': 'One task per line\ne.g.\nKickoff notes\nInitial prototype\nReview & ship',
                }
            ),
            'tags': forms.CheckboxSelectMultiple(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tags'].queryset = Tag.objects.all()
        self.fields['tags'].required = False

    def clean_new_tags(self):
        raw = self.cleaned_data.get('new_tags', '')
        for name in parse_tag_names(raw):
            if len(name) > 50:
                raise forms.ValidationError(
                    f'Tag "{name[:20]}..." must be 50 characters or fewer.'
                )
        return raw

    def save(self, commit=True):
        template = super().save(commit=False)
        if commit:
            template.save()
            self.save_m2m()
            extra_tags = get_or_create_tags(self.cleaned_data.get('new_tags', ''))
            if extra_tags:
                template.tags.add(*extra_tags)
        return template


class RequirementRevisionForm(forms.Form):
    content = forms.CharField(
        label='New revision draft',
        widget=forms.Textarea(
            attrs={'rows': 3, 'placeholder': 'Draft requirement revision...'}
        ),
    )


class ArchitectureDecisionForm(forms.Form):
    requirement_revision = forms.IntegerField(min_value=1)
    title = forms.CharField(max_length=200)
    rationale = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}))


class RequirementCreateForm(forms.Form):
    key = forms.CharField(
        max_length=40,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. REQ-01'}),
    )
    content = forms.CharField(
        required=False,
        label='Initial draft (optional)',
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Optional Rev 1 draft text...'}),
    )


class DecisionSupersedeForm(forms.Form):
    requirement_revision = forms.IntegerField(min_value=1)
    title = forms.CharField(max_length=200)
    rationale = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}))
    expected_version = forms.IntegerField(min_value=1)


class VerificationCaseForm(forms.Form):
    code = forms.CharField(
        max_length=20,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. TC-1'}),
    )
    expected_outcome = forms.CharField(
        widget=forms.TextInput(attrs={'placeholder': 'Expected observable pass condition'}),
    )
    description = forms.CharField(required=False)
    is_mandatory = forms.BooleanField(required=False, initial=True)


class CandidateManifestForm(forms.Form):
    candidate_id = forms.CharField(
        max_length=64,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. cand-001'}),
    )
    declared_files = forms.CharField(
        widget=forms.Textarea(
            attrs={'rows': 2, 'placeholder': 'Relative paths, one per line or comma-separated'}
        ),
    )
    git_head = forms.CharField(max_length=64, required=False)

    def get_file_list(self):
        raw = self.cleaned_data.get('declared_files', '')
        parts = []
        for line in raw.splitlines():
            for item in line.split(','):
                clean = item.strip()
                if clean:
                    parts.append(clean)
        return parts


class EvidenceRecordForm(forms.Form):
    candidate_id = forms.IntegerField(min_value=1)
    outcome = forms.ChoiceField(choices=EvidenceRecord.Outcome.choices)
    artifact_ref = forms.CharField(max_length=255, required=False)
    exit_code = forms.IntegerField(required=False)
