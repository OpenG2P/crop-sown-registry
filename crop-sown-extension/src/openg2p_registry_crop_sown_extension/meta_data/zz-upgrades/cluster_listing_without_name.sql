-- Upgrade: the Cluster list no longer repeats the cluster's name.
--
-- The staff portal's register list always shows the record name and the ID in its first
-- two columns, and a cluster's record name is its cluster name. So the Cluster Name
-- listing field showed the name a second time and pushed the list past the screen's
-- width. Fresh installs get the listing fields without it from
-- register-metadata/20_cluster_register.sql, which inserts with ON CONFLICT DO NOTHING,
-- so an install that already has the Cluster register needs this file.
--
-- It changes the listing fields only while they are still exactly the earlier shipped
-- ones; a register whose listing fields were changed after install is left alone. It is
-- idempotent: on a fresh install, or on a second run, it matches nothing. The filters
-- keep Cluster Name, and the search still finds a cluster by its name.
UPDATE "public"."g2p_register_schemas"
   SET search_result_schema = '[{"field_name": "functional_record_id", "display_label": "Cluster ID", "order": 1}, {"field_name": "programme_cluster_code", "display_label": "Programme Cluster Code", "order": 2}, {"field_name": "crop", "display_label": "Crop", "order": 3}, {"field_name": "geo_lowest_level_value_id", "display_label": "Woreda", "order": 4}, {"field_name": "number_of_smallholders", "display_label": "Smallholders", "order": 5}, {"field_name": "cluster_area_ha", "display_label": "Area (ha)", "order": 6}]'
 WHERE register_id = 'c5000000-0000-4000-8000-0000000c0001'
   AND search_result_schema::jsonb = '[{"field_name": "functional_record_id", "display_label": "Cluster ID", "order": 1}, {"field_name": "programme_cluster_code", "display_label": "Programme Cluster Code", "order": 2}, {"field_name": "cluster_name", "display_label": "Cluster Name", "order": 3}, {"field_name": "crop", "display_label": "Crop", "order": 4}, {"field_name": "geo_lowest_level_value_id", "display_label": "Woreda", "order": 5}, {"field_name": "number_of_smallholders", "display_label": "Smallholders", "order": 6}, {"field_name": "cluster_area_ha", "display_label": "Area (ha)", "order": 7}]'::jsonb;
