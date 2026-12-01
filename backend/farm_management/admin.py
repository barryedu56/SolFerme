from django.contrib import admin
from .models import (
    User, Farm, FarmUser, Lot, Production, Sale, Feed,
    HealthRecord, ChickenMovement, Employee, Expense,
    FeedInventory, HealthInventory, FeedPurchase, HealthPurchase,
    Reminder, ActivityLog, Payroll, Task, Attendance, HealthAlert,
    PreparedFeedInventory, FeedPreparation, FeedPreparationIngredient,
    Bonus, EmployeeRequest, PasswordResetCode, EggConversion, ContactMessage,
    DeviceToken
)

@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ('email', 'name', 'role', 'is_staff', 'is_active')
    search_fields = ('email', 'name')

@admin.register(Farm)
class FarmAdmin(admin.ModelAdmin):
    list_display = ('name', 'owner', 'location')

@admin.register(Lot)
class LotAdmin(admin.ModelAdmin):
    list_display = ('name', 'farm', 'status', 'current_quantity')

admin.site.register(FarmUser)
admin.site.register(Production)
admin.site.register(Sale)
admin.site.register(Feed)
admin.site.register(HealthRecord)
admin.site.register(ChickenMovement)
admin.site.register(Employee)
admin.site.register(Expense)
admin.site.register(FeedInventory)
admin.site.register(HealthInventory)
admin.site.register(FeedPurchase)
admin.site.register(HealthPurchase)
admin.site.register(Reminder)
admin.site.register(ActivityLog)
admin.site.register(Payroll)
admin.site.register(Task)
admin.site.register(Attendance)
admin.site.register(HealthAlert)
admin.site.register(PreparedFeedInventory)
admin.site.register(FeedPreparation)
admin.site.register(FeedPreparationIngredient)
admin.site.register(Bonus)
admin.site.register(EmployeeRequest)
admin.site.register(PasswordResetCode)
admin.site.register(EggConversion)


@admin.register(DeviceToken)
class DeviceTokenAdmin(admin.ModelAdmin):
    list_display = ('user', 'platform', 'updated_at')
    list_filter = ('platform',)
    search_fields = ('user__email', 'token')


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ('name', 'email', 'subject', 'is_handled', 'created_at')
    list_filter = ('is_handled', 'created_at')
    search_fields = ('name', 'email', 'subject', 'message')
    readonly_fields = ('name', 'email', 'subject', 'message', 'ip_address', 'created_at')


from .models import StockAdjustment  # noqa: E402


@admin.register(StockAdjustment)
class StockAdjustmentAdmin(admin.ModelAdmin):
    list_display = ('date', 'farm', 'item_type', 'item_name', 'quantity_delta', 'reason', 'status', 'created_by')
    list_filter = ('item_type', 'status', 'farm')
    search_fields = ('item_name', 'reason')


from .models import FeedPlan, RecurringCharge  # noqa: E402


@admin.register(FeedPlan)
class FeedPlanAdmin(admin.ModelAdmin):
    list_display = ('lot', 'feed_name', 'daily_qty_kg', 'times', 'start_date', 'end_date', 'status', 'last_run_date', 'last_message')
    list_filter = ('status', 'farm')


@admin.register(RecurringCharge)
class RecurringChargeAdmin(admin.ModelAdmin):
    list_display = ('description', 'farm', 'lot', 'amount', 'start_date', 'end_date', 'status')
    list_filter = ('status', 'farm')



from .models import ProductionPlan  # noqa: E402


@admin.register(ProductionPlan)
class ProductionPlanAdmin(admin.ModelAdmin):
    list_display = ('lot', 'daily_casiers', 'start_date', 'end_date', 'status', 'last_run_date')
    list_filter = ('status', 'farm')
