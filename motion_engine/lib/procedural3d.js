(function (global) {
  "use strict";

  function buildProcedural3DCutaway(THREE, subject, accentHex, clipPlanes) {
    var root = new THREE.Group();
    var outerGroup = new THREE.Group();
    outerGroup.name = "outer_shell";
    var coreGroup = new THREE.Group();
    coreGroup.name = "inner_core";

    var accentColor = new THREE.Color(accentHex || "#22D3EE");
    var shellMat = new THREE.MeshStandardMaterial({
      color: 0x334155,
      roughness: 0.65,
      metalness: 0.2,
      clippingPlanes: clipPlanes || [],
      clipShadows: false,
      side: THREE.DoubleSide,
    });
    var trimMat = new THREE.MeshStandardMaterial({
      color: 0x64748b,
      roughness: 0.5,
      metalness: 0.35,
      clippingPlanes: clipPlanes || [],
      side: THREE.DoubleSide,
    });
    var coreMat = new THREE.MeshStandardMaterial({
      color: accentColor,
      emissive: accentColor,
      emissiveIntensity: 0.55,
      roughness: 0.3,
      metalness: 0.1,
    });
    var greenMat = new THREE.MeshStandardMaterial({
      color: 0x22c55e,
      emissive: 0x16a34a,
      emissiveIntensity: 0.35,
      roughness: 0.35,
    });

    if (subject === "agri_farm_shed") {
      var roof = new THREE.Mesh(new THREE.ConeGeometry(2.2, 1.1, 4), trimMat);
      roof.position.y = 1.35;
      roof.rotation.y = Math.PI / 4;
      var walls = new THREE.Mesh(new THREE.BoxGeometry(2.8, 1.5, 2.8), shellMat);
      walls.position.y = 0.05;
      outerGroup.add(roof, walls);

      for (var i = -1; i <= 1; i++) {
        var silo = new THREE.Mesh(new THREE.CylinderGeometry(0.28, 0.28, 1.1, 14), i === 0 ? coreMat : greenMat);
        silo.position.set(i * 0.72, -0.05, 0);
        coreGroup.add(silo);
      }
    } else if (subject === "machine_gear") {
      var casing = new THREE.Mesh(new THREE.BoxGeometry(2.6, 2.0, 2.2), shellMat);
      outerGroup.add(casing);
      var gear1 = new THREE.Mesh(new THREE.TorusGeometry(0.62, 0.18, 10, 18), coreMat);
      gear1.position.set(-0.35, 0.15, 0);
      var gear2 = new THREE.Mesh(new THREE.TorusGeometry(0.42, 0.14, 10, 14), greenMat);
      gear2.position.set(0.55, -0.2, 0.15);
      coreGroup.add(gear1, gear2);
    } else if (subject === "document_stack") {
      var folder = new THREE.Mesh(new THREE.BoxGeometry(2.3, 2.8, 0.7), shellMat);
      outerGroup.add(folder);
      for (var d = 0; d < 3; d++) {
        var sheet = new THREE.Mesh(new THREE.BoxGeometry(1.7, 0.42, 0.16), d === 1 ? coreMat : greenMat);
        sheet.position.set(0, 0.65 - d * 0.65, 0);
        coreGroup.add(sheet);
      }
    } else if (subject === "bank_flow" || subject === "factory_process") {
      var base = new THREE.Mesh(new THREE.BoxGeometry(3.0, 1.9, 2.2), shellMat);
      var cap = new THREE.Mesh(new THREE.BoxGeometry(3.2, 0.35, 2.4), trimMat);
      cap.position.y = 1.12;
      outerGroup.add(base, cap);
      for (var b = -1; b <= 1; b++) {
        var col = new THREE.Mesh(
          new THREE.BoxGeometry(0.48, 0.7 + (b + 1) * 0.35, 0.55),
          b === 1 ? greenMat : coreMat
        );
        col.position.set(b * 0.78, -0.35 + (b + 1) * 0.17, 0);
        coreGroup.add(col);
      }
    } else {
      // vault_finance (default)
      var vaultBody = new THREE.Mesh(new THREE.BoxGeometry(2.5, 2.4, 2.3), shellMat);
      var dial = new THREE.Mesh(new THREE.CylinderGeometry(0.65, 0.65, 0.25, 20), trimMat);
      dial.rotation.x = Math.PI / 2;
      dial.position.set(0, 0, 1.2);
      outerGroup.add(vaultBody, dial);

      var bar1 = new THREE.Mesh(new THREE.BoxGeometry(0.46, 0.75, 0.6), trimMat);
      bar1.position.set(-0.68, -0.45, 0);
      var bar2 = new THREE.Mesh(new THREE.BoxGeometry(0.46, 1.25, 0.6), greenMat);
      bar2.position.set(0, -0.2, 0);
      var bar3 = new THREE.Mesh(new THREE.BoxGeometry(0.46, 1.75, 0.6), coreMat);
      bar3.position.set(0.68, 0.05, 0);
      coreGroup.add(bar1, bar2, bar3);
    }

    root.add(coreGroup);
    root.add(outerGroup);
    return { root: root, outerGroup: outerGroup, coreGroup: coreGroup };
  }

  global.MahapreneurProcedural3D = {
    buildProcedural3DCutaway: buildProcedural3DCutaway,
  };
})(window);
