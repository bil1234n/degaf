# A booking is only "completed" once the job is done AND the rest of the price is paid.
# "Report a problem" now stores a required reason and explanation; live trips remember walking or driving.

from decimal import Decimal

from django.db import migrations, models


def _balance(booking):
    amount = booking.final_price if booking.final_price is not None else booking.quoted_price
    amount = amount or Decimal("0")
    if booking.fee_status == "paid":
        amount -= booking.commission_amount or Decimal("0")
    return max(amount, Decimal("0"))


def to_payment_due(apps, schema_editor):
    """Jobs marked done whose rest isn't paid yet wait for payment instead of showing as completed."""
    Booking = apps.get_model("bookings", "Booking")
    BookingEvent = apps.get_model("bookings", "BookingEvent")
    for booking in Booking.objects.filter(status__in=["completed", "disputed"]).exclude(completed_at=None):
        booking.work_done_at = booking.completed_at
        fields = ["work_done_at"]
        if booking.status == "completed" and booking.payment_status != "paid" and _balance(booking) > 0:
            booking.status = "payment_due"
            booking.completed_at = None
            fields += ["status", "completed_at"]
            BookingEvent.objects.create(booking=booking, from_status="completed", to_status="payment_due",
                                        note="Waiting for the rest of the payment before the booking is completed")
        booking.save(update_fields=fields)


def back_to_completed(apps, schema_editor):
    Booking = apps.get_model("bookings", "Booking")
    for booking in Booking.objects.filter(status="payment_due"):
        booking.status = "completed"
        booking.completed_at = booking.work_done_at
        booking.save(update_fields=["status", "completed_at"])


class Migration(migrations.Migration):

    dependencies = [
        ("bookings", "0003_request_first_flow"),
    ]

    operations = [
        migrations.AddField(
            model_name="booking",
            name="dispute_details",
            field=models.TextField(blank=True, max_length=1000),
        ),
        migrations.AddField(
            model_name="booking",
            name="dispute_reason",
            field=models.CharField(
                blank=True,
                choices=[
                    ("not_done", "The work isn't done or isn't finished"),
                    ("poor_quality", "Poor quality work"),
                    ("no_show", "The professional didn't come or was very late"),
                    ("price", "Disagreement about the price"),
                    ("not_paid", "The customer hasn't paid"),
                    ("damage", "Damage, theft or a safety problem"),
                    ("behaviour", "Rude or unprofessional behaviour"),
                    ("other", "Something else"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="booking",
            name="disputed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="disputed_by",
            field=models.CharField(
                blank=True,
                choices=[("customer", "Customer"), ("worker", "Worker"), ("admin", "Admin"), ("system", "System")],
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="booking",
            name="trip_mode",
            field=models.CharField(blank=True, choices=[("car", "Driving"), ("foot", "Walking")], max_length=4),
        ),
        migrations.AddField(
            model_name="booking",
            name="work_done_at",
            field=models.DateTimeField(
                blank=True, help_text="When the professional marked the job as done.", null=True
            ),
        ),
        migrations.AlterField(
            model_name="booking",
            name="completed_at",
            field=models.DateTimeField(
                blank=True, help_text="When the booking was completed: the job is done and fully paid.", null=True
            ),
        ),
        migrations.AlterField(
            model_name="booking",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Requested"),
                    ("awaiting_payment", "Accepted · awaiting booking fee"),
                    ("accepted", "Booked"),
                    ("on_the_way", "On the way"),
                    ("arrived", "Arrived"),
                    ("declined", "Declined"),
                    ("in_progress", "In progress"),
                    ("payment_due", "Job done · payment due"),
                    ("completed", "Completed"),
                    ("cancelled", "Cancelled"),
                    ("disputed", "Disputed"),
                ],
                db_index=True,
                default="pending",
                max_length=20,
            ),
        ),
        migrations.RunPython(to_payment_due, back_to_completed),
    ]
