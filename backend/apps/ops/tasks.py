from celery import shared_task


@shared_task
def post_recurring_costs() -> int:
    """Daily: post each ISP's recurring costs (bandwidth, rent, salaries…) into Expenses."""
    from .recurring import post_all

    return post_all()
