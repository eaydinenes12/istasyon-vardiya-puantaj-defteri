package tr.vardiyapuantaj.mobile;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;

public final class DayWidget extends AppWidgetProvider {
    static final String SCREEN = "widget_screen";

    @Override public void onUpdate(Context context, AppWidgetManager manager, int[] ids) {
        RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.day_widget);
        link(context, views, R.id.widget_schedule, "schedule", 1);
        link(context, views, R.id.widget_attendance, "attendance", 2);
        link(context, views, R.id.widget_requests, "requests", 3);
        manager.updateAppWidget(ids, views);
    }

    private static void link(Context context, RemoteViews views, int id, String screen, int request) {
        Intent launch = new Intent(context, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(SCREEN, screen);
        views.setOnClickPendingIntent(id, PendingIntent.getActivity(context, request, launch,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
    }
}
