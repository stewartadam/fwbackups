<?xml version="1.0"?>
<!-- Publican adds a slash to admon.graphics.path for the banner images, although
     its default already ends in one. Web hosts don't serve the images//image_left.png
     that results. Callout icons add no slash, so they keep theirs. -->
<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">
  <xsl:import href="../../../xsl/html-single.xsl"/>
  <xsl:param name="admon.graphics.path">Common_Content/images</xsl:param>
  <xsl:param name="callout.graphics.path">Common_Content/images/</xsl:param>
</xsl:stylesheet>
