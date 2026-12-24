from __future__ import annotations

import re

from django import forms
from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.models import User
from django.contrib.auth.validators import UnicodeUsernameValidator

from .models import InviteCode, PracticeRecord, Project, ResearchRun, UserProfile
from .services.video import classify_upload


INPUT_CLASS = "field-input"


class LoginForm(forms.Form):
    username = forms.CharField(
        label="账号",
        widget=forms.TextInput(attrs={"class": INPUT_CLASS, "autocomplete": "username", "autofocus": True}),
    )
    password = forms.CharField(
        label="密码",
        widget=forms.PasswordInput(attrs={"class": INPUT_CLASS, "autocomplete": "current-password"}),
    )


class RegisterForm(forms.Form):
    invite_code = forms.CharField(
        label="邀请码",
        max_length=16,
        widget=forms.TextInput(
            attrs={
                "class": INPUT_CLASS,
                "autocomplete": "off",
                "placeholder": "由管理员提供",
                "autofocus": True,
            }
        ),
    )
    username = forms.CharField(
        label="账号",
        max_length=150,
        validators=[UnicodeUsernameValidator()],
        widget=forms.TextInput(
            attrs={"class": INPUT_CLASS, "autocomplete": "username", "placeholder": "用于登录的短账号"}
        ),
    )
    display_name = forms.CharField(
        label="称呼",
        max_length=80,
        required=False,
        widget=forms.TextInput(attrs={"class": INPUT_CLASS, "placeholder": "希望被怎么称呼"}),
    )
    email = forms.EmailField(
        label="邮箱",
        required=False,
        widget=forms.EmailInput(attrs={"class": INPUT_CLASS, "autocomplete": "email"}),
    )
    password1 = forms.CharField(
        label="密码",
        widget=forms.PasswordInput(attrs={"class": INPUT_CLASS, "autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="再输入一次密码",
        widget=forms.PasswordInput(attrs={"class": INPUT_CLASS, "autocomplete": "new-password"}),
    )

    def clean_invite_code(self):
        raw = self.cleaned_data["invite_code"].strip().upper()
        try:
            invite = InviteCode.objects.get(code=raw)
        except InviteCode.DoesNotExist as exc:
            raise forms.ValidationError("邀请码无效。") from exc
        if not invite.is_valid:
            raise forms.ValidationError("邀请码已过期、已用完或已被撤销。")
        self.invite = invite
        return raw

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("这个账号已经存在。")
        return username

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        username = cleaned.get("username")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "两次输入的密码不一致。")
        if password1 and username:
            candidate = User(username=username, email=cleaned.get("email", ""))
            try:
                password_validation.validate_password(password1, user=candidate)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned

    def save(self):
        user = User.objects.create_user(
            username=self.cleaned_data["username"],
            email=self.cleaned_data.get("email", ""),
            password=self.cleaned_data["password1"],
        )
        profile = user.workbench_profile
        profile.display_name = self.cleaned_data.get("display_name", "").strip()
        profile.save(update_fields=["display_name", "updated_at"])
        self.invite.consume()
        return user


class ProjectCreateForm(forms.Form):
    input_text = forms.CharField(
        label="想法或链接",
        max_length=8000,
        widget=forms.Textarea(
            attrs={
                "class": "command-input",
                "rows": 6,
                "placeholder": "例如：我想做一个……\n也可以粘贴 Bilibili、GitHub 或文章链接，一行一个。",
                "spellcheck": "false",
                "data-autosize": "true",
            }
        ),
    )
    product_note = forms.CharField(
        label="作品类型补充（可选）",
        max_length=1200,
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field-input field-textarea product-note-input",
                "rows": 3,
                "placeholder": "例如：这是 2D AIGC 动画、3D 建模动画、实拍口播、动态图形或软件录屏。只写你知道的部分。",
                "spellcheck": "false",
            }
        ),
        help_text="系统会把它当补充线索，不会覆盖实际视频与来源证据；无关内容会自动忽略。",
    )
    category = forms.ChoiceField(
        label="项目类别",
        choices=[("", "自动判断"), *Project.Category.choices],
        required=False,
        widget=forms.Select(attrs={"class": "field-select"}),
    )
    mode = forms.ChoiceField(
        label="校准模式",
        choices=ResearchRun.Mode.choices,
        initial=ResearchRun.Mode.COMPREHENSIVE,
        widget=forms.RadioSelect(attrs={"class": "mode-radio"}),
    )
    depth = forms.ChoiceField(
        label="研究深度",
        choices=ResearchRun.Depth.choices,
        initial=ResearchRun.Depth.STANDARD,
        widget=forms.RadioSelect(attrs={"class": "depth-radio"}),
    )
    budget_override = forms.DecimalField(
        label="本次预算上限（元）",
        max_digits=10,
        decimal_places=2,
        min_value=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "field-input", "placeholder": "留空则使用个人档案"}),
    )
    weekly_hours_override = forms.IntegerField(
        label="本次每周可投入小时",
        min_value=1,
        max_value=160,
        required=False,
        widget=forms.NumberInput(attrs={"class": "field-input", "placeholder": "留空则使用个人档案"}),
    )
    conditions_note = forms.CharField(
        label="本次特别条件",
        max_length=500,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "field-input", "placeholder": "例如：必须保留商业使用可能、只能业余时间做"}
        ),
    )

    def clean_input_text(self):
        value = self.cleaned_data["input_text"].strip()
        if len(value) < 8:
            raise forms.ValidationError("请至少写下想做什么，或粘贴一个可以读取的链接。")
        urls = re.findall(r"https?://[^\s<>\"'，。；：！？）】》]+", value)
        if len(urls) > 8:
            raise forms.ValidationError("一次最多提交 8 个链接，避免任务失控。")
        return value

    def build_constraints(self, profile: UserProfile, urls: list[str]) -> dict:
        return {
            "budget_max": str(
                self.cleaned_data.get("budget_override")
                if self.cleaned_data.get("budget_override") is not None
                else (profile.budget_max or "")
            ),
            "weekly_hours": self.cleaned_data.get("weekly_hours_override") or profile.weekly_hours or "",
            "note": self.cleaned_data.get("conditions_note", "").strip(),
            "urls": urls,
            "mode": self.cleaned_data["mode"],
            "depth": self.cleaned_data["depth"],
        }


class ProfileForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = [
            "display_name",
            "skills",
            "budget_min",
            "budget_max",
            "weekly_hours",
            "devices",
            "resources",
            "goals",
            "risk_tolerance",
            "experience_level",
        ]
        widgets = {
            "display_name": forms.TextInput(attrs={"class": INPUT_CLASS}),
            "skills": forms.Textarea(attrs={"class": "field-input field-textarea", "rows": 4}),
            "budget_min": forms.NumberInput(attrs={"class": INPUT_CLASS, "placeholder": "0"}),
            "budget_max": forms.NumberInput(attrs={"class": INPUT_CLASS, "placeholder": "例如 3000"}),
            "weekly_hours": forms.NumberInput(attrs={"class": INPUT_CLASS, "placeholder": "例如 10"}),
            "devices": forms.TextInput(attrs={"class": INPUT_CLASS}),
            "resources": forms.Textarea(attrs={"class": "field-input field-textarea", "rows": 3}),
            "goals": forms.Textarea(attrs={"class": "field-input field-textarea", "rows": 3}),
            "risk_tolerance": forms.Select(attrs={"class": "field-select"}),
            "experience_level": forms.Select(attrs={"class": "field-select"}),
        }

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get("budget_min")
        high = cleaned.get("budget_max")
        if low is not None and high is not None and low > high:
            self.add_error("budget_max", "预算上限不能小于下限。")
        return cleaned


class PracticeRecordForm(forms.ModelForm):
    class Meta:
        model = PracticeRecord
        fields = [
            "actual_cost",
            "actual_days",
            "deliverable_url",
            "outcome_summary",
            "feedback",
            "followed_stop_condition",
        ]
        widgets = {
            "actual_cost": forms.NumberInput(attrs={"class": INPUT_CLASS, "placeholder": "实际花了多少"}),
            "actual_days": forms.NumberInput(attrs={"class": INPUT_CLASS, "placeholder": "实际用了几天"}),
            "deliverable_url": forms.URLInput(attrs={"class": INPUT_CLASS, "placeholder": "可公开或私有的成果链接"}),
            "outcome_summary": forms.Textarea(
                attrs={"class": "field-input field-textarea", "rows": 4, "placeholder": "你到底做出了什么？不要写计划，写已经发生的结果。"}
            ),
            "feedback": forms.Textarea(
                attrs={"class": "field-input field-textarea", "rows": 3, "placeholder": "他人的反馈、销量、失败记录或没有任何反馈。"}
            ),
            "followed_stop_condition": forms.Select(
                choices=[("", "尚不清楚"), (True, "是"), (False, "否")],
                attrs={"class": "field-select"},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["actual_cost"].label = "实际花费（元）"
        self.fields["actual_days"].label = "实际耗时（天）"
        self.fields["deliverable_url"].label = "成果链接"
        self.fields["outcome_summary"].label = "实际做出了什么"
        self.fields["feedback"].label = "收到的反馈"
        self.fields["followed_stop_condition"].label = "是否触发停止条件"


class ShareLinkForm(forms.Form):
    expiry_days = forms.TypedChoiceField(
        label="链接有效期",
        choices=[(7, "7 天"), (30, "30 天"), (0, "长期有效，可随时撤销")],
        coerce=int,
        initial=7,
        widget=forms.Select(attrs={"class": "field-select"}),
    )


class InviteCreateForm(forms.Form):
    note = forms.CharField(
        label="备注",
        max_length=160,
        widget=forms.TextInput(attrs={"class": INPUT_CLASS, "placeholder": "例如：首批共创用户"}),
    )
    max_uses = forms.IntegerField(label="可用次数", min_value=1, max_value=50, initial=1, widget=forms.NumberInput(attrs={"class": INPUT_CLASS}))
    valid_days = forms.IntegerField(label="有效天数", min_value=1, max_value=365, initial=14, widget=forms.NumberInput(attrs={"class": INPUT_CLASS}))


class ProjectUploadForm(forms.Form):
    file = forms.FileField(
        label="上传视频、音频或文字稿",
        widget=forms.ClearableFileInput(
            attrs={
                "class": "field-input upload-input",
                "accept": ".mp4,.webm,.mov,.mkv,.m4v,.avi,.mp3,.m4a,.wav,.ogg,.flac,.aac,.opus,.srt,.vtt,.txt,.md",
            }
        ),
    )

    def clean_file(self):
        uploaded = self.cleaned_data["file"]
        kind = classify_upload(uploaded.name)
        if kind is None:
            raise forms.ValidationError("仅支持常见视频、音频，或 SRT/VTT/TXT/MD 文字稿。")
        limits = {
            "video": settings.VIDEO_UPLOAD_MAX_BYTES,
            "audio": 100 * 1024 * 1024,
            "transcript": 5 * 1024 * 1024,
        }
        if not uploaded.size or uploaded.size > limits[kind]:
            raise forms.ValidationError(
                {
                    "video": "视频文件不能超过 300MB。",
                    "audio": "音频文件不能超过 100MB。",
                    "transcript": "字幕或文字稿不能超过 5MB。",
                }[kind]
            )
        self.upload_kind = kind
        return uploaded
