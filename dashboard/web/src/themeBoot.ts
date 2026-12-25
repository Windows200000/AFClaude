// Sets the reader's look before the first paint (D-443). Its own small file, loaded by a plain
// <script> ahead of the stylesheet in both templates: the CSP allows no inline script, and the app's
// module script runs too late, the page would flash dark first.
import { motionFor, showMotion, showTheme, storedMotion, storedTheme } from "./theme.ts";

showTheme(storedTheme());
// and nothing may move on the first paint where nothing should
showMotion(motionFor(storedMotion()));
