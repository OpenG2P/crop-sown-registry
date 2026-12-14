-- Upgrade: the Cluster's coordinator phone takes a phone number only.
--
-- 20_cluster_register.sql inserts the Cluster section with ON CONFLICT DO NOTHING, so on an
-- install that already holds it the field's new check never arrives. This brings such an
-- install to what a fresh install gets: the coordinator phone accepts an optional + and 7 to 20
-- digits or spaces, like the phone fields of the other registries, in the intake form and in
-- change requests (both use this section). It is idempotent: on a fresh install, or on a
-- second run, it matches nothing. Phone numbers already stored are left as they are.
UPDATE "public"."g2p_register_sections"
   SET section_ui_schema = jsonb_set(
         section_ui_schema,
         '{panels,0,panels,2,widgets,1,widget-data-validation}',
         '{"pattern": "^\\+?[0-9 ]{7,20}$", "patternMessage": "Enter a phone number, e.g. +251911000000"}'::jsonb)
 WHERE section_id = 'cluster_cluster_details_section_01'
   AND section_ui_schema #>> '{panels,0,panels,2,widgets,1,widget-id}' = 'coordinator_phone'
   AND NOT (section_ui_schema #> '{panels,0,panels,2,widgets,1}') ? 'widget-data-validation';
