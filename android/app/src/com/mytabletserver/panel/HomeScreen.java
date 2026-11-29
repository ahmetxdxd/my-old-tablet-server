package com.mytabletserver.panel;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;

import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** The panel as Android's home screen: the HomeAlias component, switched on and off by the owner. */
final class HomeScreen {
    private HomeScreen() { }

    private static ComponentName alias(Context context) {
        return new ComponentName(context.getPackageName(), context.getPackageName() + ".HomeAlias");
    }

    static Intent intent() {
        return new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
    }

    static boolean enabled(Context context) {
        return context.getPackageManager().getComponentEnabledSetting(alias(context))
                == PackageManager.COMPONENT_ENABLED_STATE_ENABLED;
    }

    /** The home button opens the panel without asking. */
    static boolean isDefault(Context context) {
        ResolveInfo info = context.getPackageManager().resolveActivity(intent(), PackageManager.MATCH_DEFAULT_ONLY);
        return info != null && info.activityInfo.packageName.equals(context.getPackageName());
    }

    /** Other home screens Android could show. Frozen ones do not count, nor does the Settings app's stand-in. */
    static List<String> others(Context context) {
        List<String> names = new ArrayList<String>();
        for (ResolveInfo info : context.getPackageManager().queryIntentActivities(intent(), PackageManager.MATCH_DEFAULT_ONLY)) {
            String name = info.activityInfo.packageName;
            if (name.equals(context.getPackageName()) || name.equals("com.android.settings") || names.contains(name)) continue;
            names.add(name);
        }
        return names;
    }

    static String handle(Context context, String arg) {
        if (arg.equals("on") || arg.equals("off")) {
            boolean on = arg.equals("on");
            if (!on && others(context).isEmpty()) {
                return "ERR the tablet has no other home screen: bring its launcher back first (Restore all)";
            }
            context.getPackageManager().setComponentEnabledSetting(alias(context),
                    on ? PackageManager.COMPONENT_ENABLED_STATE_ENABLED : PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                    PackageManager.DONT_KILL_APP);
            context.startActivity(intent());     // Android asks which home screen to use
        } else if (!arg.equals("status")) {
            return "ERR usage: home-app on|off|status";
        }
        return "OK " + (enabled(context) ? 1 : 0) + " " + (enabled(context) && isDefault(context) ? 1 : 0)
                + " " + others(context).size();
    }

    /** Every app with an icon: "package=Label" words, the label URL-encoded, sorted by label. */
    static String apps(Context context) throws Exception {
        PackageManager manager = context.getPackageManager();
        Intent wanted = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        List<String> rows = new ArrayList<String>();
        for (ResolveInfo info : manager.queryIntentActivities(wanted, 0)) {
            String name = info.activityInfo.packageName;
            if (name.equals(context.getPackageName())) continue;
            String row = String.valueOf(info.loadLabel(manager)).trim() + "\u0000" + name;
            if (!rows.contains(row)) rows.add(row);
        }
        Collections.sort(rows, String.CASE_INSENSITIVE_ORDER);
        StringBuilder out = new StringBuilder("OK");
        for (String row : rows) {
            String[] part = row.split("\u0000");
            out.append(' ').append(part[1]).append('=').append(URLEncoder.encode(part[0], "UTF-8"));
        }
        return out.toString();
    }
}
