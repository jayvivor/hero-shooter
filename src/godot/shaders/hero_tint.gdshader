// Recolours a hero model by hue, the way a hero file's `model.tint` asks.
// Each rule turns colours near one hue into another hue, and can scale how
// vivid and how bright they are. Colours with too little saturation are left
// alone (greys and skin stay as they are).
shader_type spatial;
render_mode cull_back;

uniform sampler2D albedo_tex : filter_linear_mipmap, repeat_enable;
uniform int rule_count = 0;
uniform vec4 rule_a[4];   // hue, new hue, width, minimum saturation (hues in degrees)
uniform vec4 rule_b[4];   // saturation multiplier, value multiplier, unused, unused

vec3 rgb_to_hsv(vec3 c) {
	vec4 k = vec4(0.0, -1.0 / 3.0, 2.0 / 3.0, -1.0);
	vec4 p = mix(vec4(c.bg, k.wz), vec4(c.gb, k.xy), step(c.b, c.g));
	vec4 q = mix(vec4(p.xyw, c.r), vec4(c.r, p.yzx), step(p.x, c.r));
	float d = q.x - min(q.w, q.y);
	float e = 1.0e-10;
	return vec3(abs(q.z + (q.w - q.y) / (6.0 * d + e)), d / (q.x + e), q.x);
}

vec3 hsv_to_rgb(vec3 c) {
	vec4 k = vec4(1.0, 2.0 / 3.0, 1.0 / 3.0, 3.0);
	vec3 p = abs(fract(c.xxx + k.xyz) * 6.0 - k.www);
	return c.z * mix(k.xxx, clamp(p - k.xxx, 0.0, 1.0), c.y);
}

void fragment() {
	vec3 c = texture(albedo_tex, UV).rgb;       // as painted (sRGB), which is what the rules were written against
	vec3 hsv = rgb_to_hsv(c);
	float hue = hsv.x * 360.0;
	for (int i = 0; i < rule_count; i++) {
		if (hsv.y < rule_a[i].w) {
			continue;
		}
		float diff = abs(mod(hue - rule_a[i].x + 180.0, 360.0) - 180.0);
		if (diff <= rule_a[i].z) {
			float nh = mod(rule_a[i].y + (hue - rule_a[i].x), 360.0) / 360.0;
			c = hsv_to_rgb(vec3(nh, min(1.0, hsv.y * rule_b[i].x), min(1.0, hsv.z * rule_b[i].y)));
			break;
		}
	}
	ALBEDO = pow(c, vec3(2.2));                 // to linear light for shading
	ROUGHNESS = 0.9;
	METALLIC = 0.0;
}
