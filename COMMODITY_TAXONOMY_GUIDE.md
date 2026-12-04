# Commodity Taxonomy Reference Guide

## Overview

The commodity taxonomy is a **complete 3-level hierarchy** containing:
- **27 L1 categories** (Grains, Oilseeds, Pulses, Sugar, Coffee, Livestock, Dairy, Fruits, etc.)
- **80+ L2 commodities** (Wheat, Soybean, Corn, Cocoa, Coffee, Milk, Beef, Apples, etc.)
- **750+ L3 derivatives** (Wheat flour, Soy protein isolate, Corn starch, Cocoa butter, etc.)

**File**: `commodity_taxonomy.json`

## How to Use During Extraction

### 1. When to Extract Each Level

**Level 1 (Categories)**
- Extract when expert discusses *category-level* trends or expertise
- Example: "I work across oilseeds" → Extract L1 **AND** specific L2 commodities mentioned
- Do NOT extract L1 if only discussing specific commodities (expert might know wheat but not other grains)

**Level 2 (Commodities)** ← PRIMARY LEVEL
- Extract every specific commodity mentioned: Wheat, Soybean, Corn, Cocoa, etc.
- Assign depth: general_awareness / working_knowledge / deep_expertise
- **Most interview extractions will be L2**
- Use EXACT names from `commodity_taxonomy.json`

**Level 3 (Derivatives)**
- Extract ONLY for hyper-specialists
- Example: "I specialize in soy protein isolate" → Extract L3
- Example: "I work with flour mills" → Extract L3 "Wheat flour" if discussed
- Most interviews will have FEW or NO L3 tags
- Use EXACT names from `commodity_taxonomy.json`

### 2. Matching to Taxonomy

All extraction must use **exact names** from `commodity_taxonomy.json`. This ensures:
- Consistency across all 17 extractions
- Downstream matching and querying works correctly
- No typos or variations ("Soya" vs "Soybean", "Corn" vs "Maize")

**Example Taxonomy Structure**:
```json
{
  "Grains": {
    "Corn": ["Corn grain", "Cornmeal", "Corn flour", "Corn starch", ...],
    "Wheat": ["Wheat grain", "Wheat flour", "Semolina", "Wheat bran", ...],
    "Barley": ["Feed barley grain", "Malting barley grain", "Pearled barley", ...],
    ...
  },
  "Oilseeds": {
    "Soybean": ["Soybean grain", "Soybean meal", "Crude soybean oil", ...],
    "Canola-Colza": ["Canola grain", "Canola meal", "Crude canola oil", ...],
    ...
  }
}
```

### 3. Common Commodities by Interview Type

**Commodity Traders / Merchants**
- Likely: Grains (Wheat, Corn, Barley), Oilseeds (Soybean, Canola, Sunflower)
- L2 depth: "deep_expertise" or "working_knowledge"
- L3 derivatives: Less likely (not specialist products)

**Food Manufacturers / CPG**
- Likely: Dairy (Cow Milk, Butter, Cheese), Fruits, Oilseeds (refined oils), Sugar
- L2 depth: "working_knowledge" (procurement-focused)
- L3 derivatives: More likely (e.g., "Soy protein isolate" for meat alternatives)

**Farmers / Producers**
- Likely: Single or dual L1 category (Grains OR Oilseeds)
- L2 depth: "deep_expertise" 
- L3 derivatives: Unlikely (raw commodity focus)

**Technology / Service Providers**
- Variable. May have expertise across multiple categories
- L2 depth: "general_awareness" or "working_knowledge"
- L3 derivatives: Only if specialized (e.g., "traceability for coffee cherries")

## 27 L1 Categories (Complete List)

1. **Grains** — Corn, Wheat, Hops, Rice, Barley, Oats, Sorghum, Millet, Rye, Triticale, + Organic
2. **Oilseeds** — Soybean, Sunflower, Canola-Colza, Palm Kernel, Peanut, Cottonseed, Flaxseed-linseed, Sesame, Safflower, + Organic
3. **Pulses** — Lentils, Chickpeas, Dry Beans, Dry Peas, Lupins, Mung Beans, Pigeon Peas, + Organic
4. **Sugar** — Sugarcane, Sugar beet, + Organic
5. **Coffee** — Coffee (all derivatives), + Organic
6. **Livestock** — Beef Cattle, Pork, Poultry, Sheep/Goat, + Organic
7. **Dairy** — Cow Milk, Goat Milk, Buffalo Milk, + Organic
8. **Fruits** — Apples, Bananas, Citrus, Grapes, Mangoes, Pineapples, Berries, Blueberries, Tomatoes, + Organic
9. **Legumes** — Green Beans, Fresh Peas, Broad Beans, + Organic
10. **Spices** — Black Pepper, Chili Peppers, Turmeric, Ginger, Cinnamon, Cloves, Cardamom, Saffron, Wasabi, Horseradish
11. **Nuts** — Almonds, Walnuts, Hazelnuts, Cashews, Pistachios, Brazil Nuts, Macadamia, + Organic
12. **Wine** — Grapes (wine production)
13. **Cotton** — Cotton (textiles & cottonseed), + Organic
14. **Rubber** — Natural Rubber, + Organic
15. **Hemp** — Industrial Hemp, + Organic
16. **Tea** — Tea Leaves, + Organic
17. **Cocoa** — Cocoa Beans, + Organic
18. **Vanilla** — Vanilla Beans, + Organic
19. **Agave** — Agave (tequila, syrups), + Organic
20. **Specialty Crop** — Aloe Vera, Stevia, Guar, Psyllium, Cassava, Yerba Mate, Hibiscus, Tamarind, Passion Fruit, Papaya
21. **Alternative & Synthetic Proteins** — Plant-Based, Microbial Fermentation, Cultivated Meat & Dairy, Insect Protein, Algae & Seaweed Protein
22. **Roots & Tubers** — Potato, + Organic
23. **Citrus** — Orange, Lemon, Lime, Grapefruit, Mandarins/Tangerines, + Organic
24. **Eggs & Ovoproducts** — Shell Eggs, Ovoproducts, + Organic

## Sample L2 Commodities by Category

**Grains (11 specific commodities)**:
Corn, Wheat, Hops, Rice, Barley, Oats, Sorghum, Millet, Rye, Triticale, Organic

**Oilseeds (10 specific commodities)**:
Soybean, Sunflower, Canola-Colza, Palm Kernel, Peanut, Cottonseed, Flaxseed-linseed, Sesame, Safflower, Organic

**Pulses (8 specific commodities)**:
Lentils, Chickpeas, Dry Beans, Dry Peas, Lupins, Mung Beans, Pigeon Peas, Organic

**Dairy (4 specific commodities)**:
Cow Milk, Goat Milk, Buffalo Milk, Organic

**Fruits (10 specific commodities)**:
Apples, Bananas, Citrus, Grapes, Mangoes, Pineapples, Berries, Blueberries, Tomatoes, Organic

**Nuts (8 specific commodities)**:
Almonds, Walnuts, Hazelnuts, Cashews, Pistachios, Brazil Nuts, Macadamia, Organic

## Sample L3 Derivatives

**Corn (11 derivatives)**:
- Corn grain
- Cornmeal
- Corn flour
- Corn starch
- Corn gluten meal
- Animal feed (whole/ground)
- DDGS (ethanol by-product)
- Ethanol (fuel)
- High-fructose corn syrup (HFCS)
- Bioplastics

**Wheat (11 derivatives)**:
- Wheat grain
- Wheat flour
- Semolina
- Wheat bran
- Wheat germ
- Vital wheat gluten
- Wheat starch
- Animal feed
- Ethanol (fuel)
- Bakery ingredient mixes

**Soybean (13 derivatives)**:
- Soybean grain
- Soybean meal
- Crude soybean oil
- Refined soybean oil
- Soy flour
- Textured soy protein (TSP)
- Soy protein isolate
- Lecithin
- Tofu
- Soy milk
- Biodiesel
- Oleochemicals

## Organic Category Across All L1

Every L1 category includes an **"Organic" L2 commodity** with L3 derivatives:
- Certified Organic (EU / USDA / JAS / other)
- Raw (unprocessed)
- Processed ingredients
- Feed use
- Industrial use

Extract "Organic" as L2 only if expert explicitly discusses certified organic production/trading.

## Quality Checks

When extracting commodities:

1. **Name Matching**: Use EXACT names from `commodity_taxonomy.json`
   - ✓ "Soybean" 
   - ✗ "Soya" (use Soybean)
   - ✗ "Soybeans" (singular, use Soybean)

2. **Level Accuracy**: Assign to correct level
   - ✓ L1: "Grains" (if discussing multiple grain commodities)
   - ✓ L2: "Wheat", "Corn" (specific commodities)
   - ✓ L3: "Wheat flour", "Corn starch" (specific products)
   - ✗ Don't tag L1 "Grains" if only discussing wheat (extract L2 Wheat instead)

3. **Confidence Calibration**: 
   - 0.9–1.0: Explicitly mentioned by name
   - 0.7–0.9: Clearly discussed without explicit name
   - 0.5–0.7: Implied by role/context
   - <0.5: Don't include

4. **Depth Assessment** (L2 only):
   - "deep_expertise": Core area, years of experience, can speak authoritatively
   - "working_knowledge": Has handled it operationally, understands key issues
   - "general_awareness": Knows what it is, has some exposure, but not core expertise

5. **L3 Extraction**: Very selective
   - Extract only if expert explicitly works with or specializes in the derivative
   - Example: "I run a cocoa butter fractionation facility" → Extract L3 "Cocoa butter"
   - Non-example: "We sell cocoa butter to customers" → Don't extract L3 (they're trading finished products, not specializing)

## Examples of Good Extractions

**Interview: Grain Trader**
```json
"level_1_categories": [
  {"category": "Grains", "confidence": 0.9, "evidence": "..."}
],
"level_2_commodities": [
  {"commodity": "Wheat", "depth": "deep_expertise", "confidence": 0.98, "evidence": "..."},
  {"commodity": "Corn", "depth": "working_knowledge", "confidence": 0.8, "evidence": "..."},
  {"commodity": "Barley", "depth": "general_awareness", "confidence": 0.6, "evidence": "..."}
],
"level_3_derivatives": []
```

**Interview: Soy Protein Specialist**
```json
"level_1_categories": [
  {"category": "Oilseeds", "confidence": 0.85, "evidence": "..."}
],
"level_2_commodities": [
  {"commodity": "Soybean", "depth": "deep_expertise", "confidence": 0.98, "evidence": "..."}
],
"level_3_derivatives": [
  {"derivative": "Soy protein isolate", "confidence": 0.95, "evidence": "..."},
  {"derivative": "Textured soy protein (TSP)", "confidence": 0.8, "evidence": "..."}
]
```

**Interview: Food Manufacturer (Multi-Category)**
```json
"level_1_categories": [
  {"category": "Oilseeds", "confidence": 0.8, "evidence": "..."},
  {"category": "Dairy", "confidence": 0.85, "evidence": "..."}
],
"level_2_commodities": [
  {"commodity": "Soybean", "depth": "working_knowledge", "confidence": 0.75, "evidence": "..."},
  {"commodity": "Canola-Colza", "depth": "working_knowledge", "confidence": 0.7, "evidence": "..."},
  {"commodity": "Cow Milk", "depth": "working_knowledge", "confidence": 0.8, "evidence": "..."}
],
"level_3_derivatives": [
  {"derivative": "Refined soybean oil", "confidence": 0.85, "evidence": "..."}
]
```

---

**Remember**: Consistency in naming is critical. Use EXACT commodity/derivative names from `commodity_taxonomy.json`.
