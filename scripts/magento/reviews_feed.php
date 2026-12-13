<?php
// Google Merchant Center product reviews feed (schema 2.4) from Magento's approved
// product reviews. Read-only: it only SELECTs. Run from the Magento docroot:
//   php ~/reviews_feed.php > ~/reviews.xml
$c = include "app/etc/env.php";
$d = $c["db"]["connection"]["default"];
$p = $c["db"]["table_prefix"] ?? "";
$h = explode(":", $d["host"]);
$m = new mysqli($h[0], $d["username"], $d["password"], $d["dbname"], isset($h[1]) ? (int)$h[1] : 3306);
$m->set_charset("utf8mb4");
$base = "https://alphabet-trains.com/";

function attr_id($m, $p, $code) {
    $r = $m->query("SELECT a.attribute_id FROM {$p}eav_attribute a JOIN {$p}eav_entity_type t ON t.entity_type_id=a.entity_type_id
                    WHERE t.entity_type_code='catalog_product' AND a.attribute_code='" . $m->real_escape_string($code) . "'")->fetch_row();
    return $r ? (int)$r[0] : 0;
}
function x($s) {
    $s = preg_replace('/[^\x{9}\x{A}\x{D}\x{20}-\x{D7FF}\x{E000}-\x{FFFD}]/u', '', (string)$s);
    return htmlspecialchars($s, ENT_XML1 | ENT_QUOTES, "UTF-8");
}

$name = attr_id($m, $p, "name");
// Same fields the Amasty Google product feed sends (g:gtin = gtin_google, g:mpn = mpn_google,
// g:brand = manufacturer), so Google can match each review to the product (Dec 13 2026: the old
// "gtin" field was empty for all 446 reviews -> "Missing or invalid product_id").
$gtin = attr_id($m, $p, "gtin_google");
$mpn = attr_id($m, $p, "mpn_google");
$brand = attr_id($m, $p, "manufacturer");
function val_sql($p, $aid, $alias) {   // varchar or text value, default store
    return "COALESCE((SELECT v.value FROM {$p}catalog_product_entity_varchar v WHERE v.entity_id=e.entity_id AND v.attribute_id=$aid AND v.store_id=0 LIMIT 1),
                     (SELECT t.value FROM {$p}catalog_product_entity_text t WHERE t.entity_id=e.entity_id AND t.attribute_id=$aid AND t.store_id=0 LIMIT 1)) AS $alias";
}

$sql = "SELECT r.review_id, r.created_at, d.title, d.detail, d.nickname, e.sku,
  (SELECT ROUND(AVG(v.value)) FROM {$p}rating_option_vote v WHERE v.review_id=r.review_id) AS rating,
  (SELECT n.value FROM {$p}catalog_product_entity_varchar n WHERE n.entity_id=e.entity_id AND n.attribute_id=$name AND n.store_id=0 LIMIT 1) AS pname,
  " . val_sql($p, $gtin, "gtin") . ",
  " . val_sql($p, $mpn, "mpn") . ",
  COALESCE((SELECT o.value FROM {$p}catalog_product_entity_int b JOIN {$p}eav_attribute_option_value o ON o.option_id=b.value AND o.store_id=0
     WHERE b.entity_id=e.entity_id AND b.attribute_id=$brand AND b.store_id=0 LIMIT 1),
     (SELECT bv.value FROM {$p}catalog_product_entity_varchar bv WHERE bv.entity_id=e.entity_id AND bv.attribute_id=$brand AND bv.store_id=0 LIMIT 1)) AS brand,
  (SELECT u.request_path FROM {$p}url_rewrite u WHERE u.entity_type='product' AND u.entity_id=e.entity_id
     AND u.redirect_type=0 AND u.metadata IS NULL ORDER BY LENGTH(u.request_path) LIMIT 1) AS path
FROM {$p}review r
JOIN {$p}review_detail d ON d.review_id=r.review_id
JOIN {$p}catalog_product_entity e ON e.entity_id=r.entity_pk_value
WHERE r.status_id=1 AND r.entity_id=1
ORDER BY r.review_id";

$out = [];
$skipped = 0;
$n_gtin = $n_pair = $n_none = 0;
$q = $m->query($sql);
while ($r = $q->fetch_assoc()) {
    $content = trim(strip_tags((string)$r["detail"]));
    $rating = (int)$r["rating"];
    if ($content === "" || $rating < 1 || $rating > 5 || !$r["path"]) { $skipped++; continue; }
    $url = $base . $r["path"];
    $who = trim((string)$r["nickname"]);
    $reviewer = $who === "" ? "<reviewer><name is_anonymous=\"true\">Anonymous</name></reviewer>"
                            : "<reviewer><name>" . x($who) . "</name></reviewer>";
    $g = trim((string)$r["gtin"]); $mp = trim((string)$r["mpn"]); $b = trim((string)$r["brand"]);
    if ($g !== "") $n_gtin++; elseif ($mp !== "" && $b !== "") $n_pair++; else $n_none++;
    $ids = "";   // schema order: gtins, mpns, skus, brands
    if ($g !== "") $ids .= "<gtins><gtin>" . x($g) . "</gtin></gtins>";
    if ($mp !== "") $ids .= "<mpns><mpn>" . x($mp) . "</mpn></mpns>";
    $ids .= "<skus><sku>" . x($r["sku"]) . "</sku></skus>";
    if ($b !== "") $ids .= "<brands><brand>" . x($b) . "</brand></brands>";
    $ts = str_replace(" ", "T", $r["created_at"]) . "Z";
    $title = trim(strip_tags((string)$r["title"]));
    $out[] = "<review><review_id>" . (int)$r["review_id"] . "</review_id>" . $reviewer
        . "<review_timestamp>$ts</review_timestamp>"
        . ($title !== "" ? "<title>" . x($title) . "</title>" : "")
        . "<content>" . x($content) . "</content>"
        . "<review_url type=\"group\">" . x($url) . "</review_url>"
        . "<ratings><overall min=\"1\" max=\"5\">$rating</overall></ratings>"
        . "<products><product><product_ids>$ids</product_ids>"
        . "<product_name>" . x($r["pname"]) . "</product_name>"
        . "<product_url>" . x($url) . "</product_url></product></products></review>";
}
echo '<?xml version="1.0" encoding="UTF-8"?>' . "\n";
echo '<feed xmlns:vc="http://www.w3.org/2007/XMLSchema-versioning" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
   . ' xsi:noNamespaceSchemaLocation="http://www.google.com/shopping/reviews/schema/product/2.4/product_reviews.xsd">' . "\n";
echo "<version>2.4</version><publisher><name>Alphabet Trains &amp; Toys</name></publisher><reviews>\n";
echo implode("\n", $out), "\n</reviews></feed>\n";
fwrite(STDERR, count($out) . " reviews written, $skipped skipped (no text, no star rating, or product no longer has a page)\n");
fwrite(STDERR, "Matching: $n_gtin with GTIN, $n_pair with brand + MPN, $n_none with neither (Google can only guess those)\n");
if (!$gtin || !$mpn) fwrite(STDERR, "WARNING: attribute gtin_google or mpn_google not found\n");
