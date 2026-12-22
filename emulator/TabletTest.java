import android.content.res.Resources;
import android.content.res.loader.ResourcesLoader;
import android.content.res.loader.ResourcesProvider;
import android.os.ParcelFileDescriptor;
import java.io.File;
import java.util.Arrays;
import java.util.HashMap;
import java.nio.file.Files;
import java.nio.file.Path;

public class TabletTest {
    static final HashMap<String, Integer> ids = new HashMap<>();

    static int id(Resources r, String type, String name) {
        int host = r.getIdentifier(name, type, "android");
        int built = ids.get(type + "/" + name);
        System.out.printf("%s emulator=%08x PixelOS=%08x%n", name, host, built);
        return built;
    }

    static void expect(Object value, Object expected) {
        if (!expected.equals(value)) throw new AssertionError(value + " != " + expected);
    }

    public static void main(String[] args) throws Exception {
        Resources base = Resources.getSystem();
        Resources r = new Resources(base.getAssets(), base.getDisplayMetrics(), base.getConfiguration());
        ResourcesLoader loader = new ResourcesLoader();
        try (ParcelFileDescriptor fd = ParcelFileDescriptor.open(new File(args[0]), ParcelFileDescriptor.MODE_READ_ONLY)) {
            loader.addProvider(ResourcesProvider.loadFromApk(fd));
        }
        r.addLoaders(loader);
        for (String line : Files.readAllLines(Path.of(args[1]))) {
            String[] parts = line.split(" ");
            ids.put(parts[0], Integer.decode(parts[1]));
        }
        expect(r.getBoolean(id(r, "bool", "config_canInternalDisplayHostDesktops")), true);
        expect(r.getInteger(id(r, "integer", "config_stableDeviceDisplayWidth")), 1720);
        expect(r.getInteger(id(r, "integer", "config_stableDeviceDisplayHeight")), 2408);
        expect(r.getInteger(id(r, "integer", "config_defaultPeakRefreshRate")), 90);
        expect(r.getInteger(id(r, "integer", "config_defaultRefreshRate")), 0);
        expect(r.getString(id(r, "string", "config_mainBuiltInDisplayCutout")), "");
        String[] flags = r.getStringArray(id(r, "array", "global_device_configs_override"));
        expect(Arrays.asList(flags).contains("activity_manager/use_compaction=true"), true);
        System.out.println("PASS: desktop capability, five display values and common config (" + flags.length + " entries)");
    }
}
