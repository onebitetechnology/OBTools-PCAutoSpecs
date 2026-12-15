# Drive reporting review · December 15, 2026

The baseline was v2.2.45-beta.56. No historical notes were edited. Only model names and synthetic evidence belong in fixtures.

## Comparing saved drive descriptions

For each of 286 numbered drive rows in 271 reports, remove the parenthesized type from the heading. Supply the remaining model and, when available, the generic SSD, HDD or Fixed hard disk media field as simulated media evidence. Leave the bus, health readings and benchmark out. Compare the baseline and candidate classifiers on identical inputs. Historical Type fields are interpreted outputs and can be wrong.

| Change | Rows |
| --- | ---: |
| SSD to NVMe SSD | 62 |
| SSD to SATA SSD | 6 |
| Unknown to NVMe SSD | 4 |
| Unknown to SATA SSD | 1 |
| Unknown to Virtual Disk | 2 |
| Unchanged | 211 |

These counts measure specificity. They cannot establish physical accuracy or predict how many live scans will change. The older Windows health fallback printed an NVMe note for RAID devices without confirming the interface. Never use that note as ground truth.

## Model references

Use bounded matches for part numbers when the controller obscures the bus. Avoid generalizing from capacity, M.2 size, vendor, speed or an arbitrary model prefix.

- WD PC [SN520](https://documents.sandisk.com/content/dam/asset-library/en_us/assets/public/western-digital/product/internal-drives/pc-sn520-ssd/data-sheet-pc-sn520-compute.pdf), [SN740](https://documents.sandisk.com/content/dam/asset-library/en_us/assets/public/western-digital/product/internal-drives/pc-sn740-nvme-ssd/product-brief-pc-sn740-nvme-ssd.pdf), [SN810](https://www.sandisk.com/products/ssd/internal-ssd/pc-sn810-nvme-ssd)
- WD Blue [WDS](https://documents.sandisk.com/content/dam/asset-library/en_us/assets/public/western-digital/product/internal-drives/wd-blue-ssd/product-brief-wd-blue-3d-nand-sata-ssd.pdf) and [WDBNCE](https://documents.sandisk.com/content/dam/doc-library/en_us/assets/public/western-digital/product/internal-drives/wd-blue-ssd/data-sheet-wd-blue-3dnand-sata-ssd-idk.pdf)
- [Kioxia BG5](https://americas.kioxia.com/content/dam/kioxia/shared/business/ssd/client-ssd/asset/productbrief/cSSD-BG5-product-brief.pdf), [Toshiba SG6](https://www.kioxia.com/content/dam/kioxia/shared/business/ssd/client-ssd/asset/productbrief/cSSD_SG6_Series_EOL.pdf), [ADATA SU800](https://webapi3.adata.com/storage/downloadfile/datasheet_su800_25_inch_sata_ssd_en_202410151728964641.pdf), [Kingston UV500](https://www.kingston.com/en/memory/search/discontinuedmodels?partid=SUV500%2F240G)
- [Micron 2450](https://assets.micron.com/adobe/assets/urn%3Aaaid%3Aaem%3A702eaa4d-372c-4e30-b358-989a2be1f0a6/original/as/micron-2450-ssd-product-brief.pdf), [Intel SSDPEKKF256G8L on Lenovo](https://download.lenovo.com/pccbbs/mobiles_pdf/lenovo_thinkpad_p53_p73_debian10_installation_v1.0.1.pdf#page=12)
- Secondary device records for [Kingston](https://smarthdd.com/database/KINGSTON-RBUSNS8154P3256GJ1/E8FK12.3/), [Micron](https://smarthdd.com/database/MTFDHBA256TCK-1AS1AABHA/HPS0V23/), [HFM512](https://smarthdd.com/database/HFM512GD3JX016N/41020C20/), [HFM256](https://smarthdd.com/database/HFM256GDJTNI-82A0A/11000C00/), [HFM128](https://sbit.com.tw/en/productsearch.aspx?_searchtext=HFM128GD3GX013N), [Samsung MZVLW](https://smarthdd.com/database/SAMSUNG-MZVLW256HEHP-000L7/4L7QCXB7/), [truncated Samsung name](https://novabench.com/parts/storage) and [Samsung MZVLQ](https://score.nero.com/ssd-hdd-benchmark/nvme-samsung-mzvlq256hbjd-00btw).

## Windows checks before shipping

1. Compare the drive model, interface and drive letters with independently known hardware on an NVMe laptop and a SATA SSD system.
2. On a two-disk RAID controller, compare the health data to the correct disk. Verify ambiguous CSMI serials fall back to an indexed query or limited Windows data.
3. Check an external USB SSD, an unidentified disk and a virtual disk. Confirm the summary and detailed report agree and speed remains a performance rating.
4. Preview locally without uploading a note. The automated PowerShell fixtures simulate devices and do not exercise a Windows driver.
