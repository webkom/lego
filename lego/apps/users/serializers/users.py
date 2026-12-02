from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone
from rest_framework import exceptions, serializers

from lego.apps.achievements.serializers import AchievementSerializer
from lego.apps.achievements.utils.calculation_utils import achievement_score_percentage
from lego.apps.email.serializers import PublicEmailListSerializer
from lego.apps.files.fields import ImageField
from lego.apps.ical.models import ICalToken
from lego.apps.users import constants
from lego.apps.users.fields import ChristmasSlotsField
from lego.apps.users.models import AbakusGroup, Penalty, PhotoConsent, User
from lego.apps.users.serializers.abakus_groups import PublicAbakusGroupSerializer
from lego.apps.users.serializers.memberships import (
    MembershipSerializer,
    PastMembershipSerializer,
)
from lego.apps.users.serializers.penalties import PenaltySerializer
from lego.apps.users.serializers.photo_consents import PhotoConsentSerializer
from lego.utils.fields import PrimaryKeyRelatedFieldNoPKOpt


class PublicUserSerializer(serializers.ModelSerializer):
    profile_picture = ImageField(required=False, options={"height": 200, "width": 200})
    profile_picture_placeholder = ImageField(
        source="profile_picture",
        required=False,
        options={"height": 20, "width": 20, "filters": ["blur(20)"]},
    )

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "first_name",
            "last_name",
            "full_name",
            "gender",
            "profile_picture",
            "profile_picture_placeholder",
            "internal_email_address",
            "github_username",
            "linkedin_id",
        )
        read_only_fields = ("username",)


class PublicUserWithAbakusGroupsSerializer(PublicUserSerializer):
    abakus_groups = PublicAbakusGroupSerializer(many=True)

    class Meta(PublicUserSerializer.Meta):
        fields = PublicUserSerializer.Meta.fields + ("abakus_groups",)  # type: ignore


class PublicUserWithGroupsSerializer(PublicUserWithAbakusGroupsSerializer):
    past_memberships = PastMembershipSerializer(many=True)
    memberships = MembershipSerializer(many=True)
    achievements = AchievementSerializer(many=True)
    ranking = serializers.SerializerMethodField()

    def get_ranking(self, obj):
        def entry(rank_field, value):
            return {
                "value": value,
                "rank": getattr(obj, rank_field, None),
                "rank_week_ago": getattr(obj, f"{rank_field}_week_ago", None),
                "rank_month_ago": getattr(obj, f"{rank_field}_month_ago", None),
            }

        achievement_value = achievement_score_percentage(obj.achievements_score)

        has_event_count = hasattr(obj, "event_count")
        event_entry = (
            (lambda rank_field: entry(rank_field, obj.event_count))
            if has_event_count
            else (lambda rank_field: None)
        )

        return {
            "achievement_score": entry("achievement_score_rank", achievement_value),
            "achievement_score_active": entry(
                "achievement_score_active_rank", achievement_value
            ),
            "event_count": event_entry("event_count_rank"),
            "event_count_active": event_entry("event_count_active_rank"),
        }

    class Meta(PublicUserSerializer.Meta):
        fields = PublicUserWithAbakusGroupsSerializer.Meta.fields + (  # type: ignore
            "past_memberships",
            "memberships",
            "achievements",
            "ranking",
        )


class AdministrateUserSerializer(PublicUserSerializer):
    """
    Used by the events app when listing user registrations.
    """

    class Meta(PublicUserSerializer.Meta):
        fields = PublicUserSerializer.Meta.fields + ("abakus_groups",)  # type: ignore


class AdministrateUserExportSerializer(PublicUserSerializer):
    """
    Used by the events app when listing user registrations, and has permission to export user data.
    """

    class Meta(PublicUserSerializer.Meta):
        fields = AdministrateUserSerializer.Meta.fields + (
            "email",
            "phone_number",
        )  # type: ignore


class AdministrateUserAllergiesSerializer(PublicUserSerializer):
    """
    Used by the events app when listing user allergies.
    """

    class Meta(PublicUserSerializer.Meta):
        fields = AdministrateUserSerializer.Meta.fields + ("allergies",)  # type: ignore


class SearchUserSerializer(serializers.ModelSerializer):
    profile_picture = ImageField(required=False, options={"height": 200, "width": 200})
    profile_picture_placeholder = ImageField(
        source="profile_picture",
        required=False,
        options={"height": 20, "width": 20, "filters": ["blur(20)"]},
    )

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "first_name",
            "last_name",
            "full_name",
            "gender",
            "profile_picture",
            "profile_picture_placeholder",
        )


class SearchGroupSerializer(serializers.ModelSerializer):
    logo = ImageField(required=False, options={"height": 200, "width": 200})

    class Meta:
        model = AbakusGroup
        fields = ("id", "name", "type", "logo")


class Oauth2UserDataSerializer(serializers.ModelSerializer):
    """
    Basic serailizer
    """

    abakus_groups = PublicAbakusGroupSerializer(many=True)
    memberships = MembershipSerializer(many=True)
    profile_picture = ImageField(required=False, options={"height": 200, "width": 200})
    is_student = serializers.SerializerMethodField()
    is_abakus_member = serializers.BooleanField()
    sub = serializers.SerializerMethodField()

    def get_sub(self, user):
        return str(user.id)

    class Meta:
        model = User
        fields = (
            "sub",
            "id",
            "username",
            "first_name",
            "last_name",
            "full_name",
            "email_address",
            "email",
            "profile_picture",
            "gender",
            "is_active",
            "is_student",
            "abakus_groups",
            "is_abakus_member",
            "is_abakom_member",
            "memberships",
        )

    def get_is_student(self, user):
        return user.is_verified_student()


class CurrentUserSerializer(serializers.ModelSerializer):
    """
    Serializer for the /me, retrieve and update endpoint with EDIT permissions.
    Also used by our JWT handler and returned to the user when a user obtains a JWT token.
    """

    abakus_groups = PublicAbakusGroupSerializer(many=True)
    memberships = MembershipSerializer(many=True)
    profile_picture = ImageField(
        required=False, options={"height": 200, "width": 200}, allow_null=True
    )
    profile_picture_placeholder = ImageField(
        source="profile_picture",
        required=False,
        options={"height": 20, "width": 20, "filters": ["blur(20)"]},
    )
    ical_token = serializers.SerializerMethodField("get_user_ical_token")
    penalties = serializers.SerializerMethodField("get_valid_penalties")
    is_student = serializers.SerializerMethodField()
    is_abakus_member = serializers.BooleanField()
    past_memberships = PastMembershipSerializer(many=True)
    abakus_email_lists = PublicEmailListSerializer(many=True)
    photo_consents = serializers.SerializerMethodField()
    achievements = AchievementSerializer(many=True)
    achievements_score = serializers.SerializerMethodField()
    command_suggestions = serializers.SerializerMethodField()
    christmas_slots = ChristmasSlotsField(child=serializers.IntegerField())

    def get_user_ical_token(self, user):
        ical_token = ICalToken.objects.get_or_create(user=user)[0]
        return ical_token.token

    def get_valid_penalties(self, user):
        qs = Penalty.objects.valid().filter(user=user)
        serializer = PenaltySerializer(instance=qs, many=True)
        return serializer.data

    def get_photo_consents(self, user):
        pc = PhotoConsent.get_consents(user)
        return PhotoConsentSerializer(instance=pc, many=True).data

    def get_is_student(self, user):
        return user.is_verified_student()

    def validate_username(self, username):
        """
        It is not possible to change username tom something that exists.
        Used to remove case-sensitivity.
        """
        username_exists = (
            User.objects.filter(username__iexact=username)
            .exclude(id=self.instance.id)
            .exists()
        )

        if username_exists:
            raise exceptions.ValidationError("Username exists")

        return username

    def validate_christmas_slots(self, slots):
        now = timezone.now().astimezone(ZoneInfo("Europe/Oslo"))
        year = now.year if now.month == 12 else now.year - 1
        deadline = datetime(year, 12, 31, 23, 59, 59, tzinfo=ZoneInfo("Europe/Oslo"))

        if now > deadline:
            raise serializers.ValidationError(
                f"This field cannot be edited after 31st of December {year}."
            )
        for slot in slots:
            if slot <= 0 or slot > now.day:
                raise serializers.ValidationError("There is an invalid slot number.")

        stored = {s % 100: s for s in self.instance.christmas_slots}
        result = {}
        for slot in slots:
            if slot in stored:
                result[slot] = stored[slot]
            else:
                result[slot] = int(now.timestamp()) * 100 + slot

        return list(result.values())

    def get_achievements_score(self, obj):
        return achievement_score_percentage(obj.achievements_score)

    def get_command_suggestions(self, obj):
        return obj.get_command_suggestions()

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "first_name",
            "last_name",
            "full_name",
            "email",
            "email_address",
            "phone_number",
            "email_lists_enabled",
            "profile_picture",
            "profile_picture_placeholder",
            "gender",
            "allergies",
            "is_active",
            "is_student",
            "abakus_email_lists",
            "abakus_groups",
            "is_abakus_member",
            "is_abakom_member",
            "penalties",
            "ical_token",
            "memberships",
            "past_memberships",
            "internal_email_address",
            "selected_theme",
            "permissions_per_group",
            "photo_consents",
            "github_username",
            "linkedin_id",
            "achievements",
            "achievements_score",
            "command_suggestions",
            "christmas_slots",
        )


class ChangeGradeSerializer(serializers.Serializer):
    group = PrimaryKeyRelatedFieldNoPKOpt(
        allow_null=True,
        queryset=AbakusGroup.objects.all().filter(type=constants.GROUP_GRADE),
    )
