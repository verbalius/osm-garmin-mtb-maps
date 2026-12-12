import java.awt.geom.Area;
import java.awt.geom.Path2D;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.List;

/**
 * Checks an Osmosis .poly file the way splitter and mkgmap read it: every section must be a
 * "singular" java.awt.geom.Area. Java rejects some valid, complex rings (long coastlines),
 * so the builder simplifies the sections this reports as false.
 *
 * Usage: java PolyCheck.java area.poly   prints one line per section: "<index> true|false"
 */
public class PolyCheck {
    public static void main(String[] args) throws Exception {
        List<String> lines = Files.readAllLines(Paths.get(args[0]));
        int i = 1, section = 0;                     // line 0 is the file name
        while (i < lines.size()) {
            String head = lines.get(i++).trim();
            if (head.isEmpty()) continue;
            if (head.equals("END")) break;          // end of file
            Path2D.Double path = new Path2D.Double();
            boolean first = true;
            while (i < lines.size()) {
                String l = lines.get(i++).trim();
                if (l.equals("END")) break;
                if (l.isEmpty()) continue;
                String[] t = l.split("\\s+");
                double x = Double.parseDouble(t[0]), y = Double.parseDouble(t[1]);
                if (first) { path.moveTo(x, y); first = false; } else path.lineTo(x, y);
            }
            path.closePath();
            System.out.println(section++ + " " + new Area(path).isSingular());
        }
    }
}
